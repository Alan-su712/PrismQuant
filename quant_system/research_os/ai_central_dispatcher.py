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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.paths import RUNTIME
from quant_system.runtime_config import RuntimeConfigConflict, parse_strict_json
from quant_system.research_os.asymmetric_scheduler import (
    AsymmetricFactorScheduler,
    build_plain_language_brief,
)
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS, _align_universe_panel, run_cross_sectional_momentum_analysis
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
    _INTERVAL_SEC,
    audit_panel_data_integrity,
    check_panel_timing,
    get_warehouse_status,
    has_synthetic_bars,
    load_rich_bars_many,
)
from quant_system.research_os.factor_lab import (
    compute_factor_correlation_matrix,
    evaluate_factor_expression,
    evaluate_factor_library_with_tree,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.hmm_regime import REGIME_META, canonicalize_market, fit_hmm_regimes
from quant_system.research_os.nested_validation import (
    account_nested_trials, evaluate_nested_walk_forward, prepare_incremental_audits,
)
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


def _review_observed_until(evidence: Any) -> int | None:
    """审稿可见的所有行情均须有收据。未使用与使用后缺凭证须明确区分。"""
    if not isinstance(evidence, dict) or set(evidence) != {"primary", "anchor", "blind"}:
        return None
    last = 0
    for name, proof in evidence.items():
        if name != "primary" and proof == "unused":
            continue
        if not isinstance(proof, dict):
            return None
        receipt, observed = proof.get("receipts_id"), proof.get("observed_until_ns")
        if (not isinstance(receipt, str) or len(receipt) != 64 or not all(c in "0123456789abcdef" for c in receipt)
                or type(observed) is not int or observed <= 0):
            return None
        last = max(last, observed)
    return (last + 999_999_999) // 1_000_000_000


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


def _last_closed_open(market: str, interval: str, now: int) -> int:
    """同步门槛按仓库的开柱秒计算。日线要到下一世界时零点才可能完整。"""
    step = _INTERVAL_SEC[interval]
    if market == "crypto":
        return now // step * step - step
    from quant_system.calendar import ET, session_bounds

    today = datetime.fromtimestamp(now, ET).date()
    day = today
    while True:
        session = session_bounds(day, as_of=today)
        if session and now >= session[0].timestamp():
            start, end = (int(t.timestamp()) for t in session)
            latest = min(end - 1, now - step) // step * step
            if latest >= start // step * step:
                return latest
        day -= timedelta(days=1)


def _warehouse_is_stale(datasets, pool: str, market: str, interval: str, minimum: int, now: int) -> bool:
    """已存足够多的标的，不代表最新一根收盘后收到过终版。"""
    expected = _last_closed_open(market, interval, now)
    universe = {
        "crypto": CRYPTO_RICH_UNIVERSE, "crypto_broad": CRYPTO_BROAD_36_UNIVERSE,
        "tradfi": TRADFI_RICH_UNIVERSE, "tradfi_50": TRADFI_BROAD_50_UNIVERSE,
    }[pool]
    fresh = set()
    for row in datasets:
        if row.get("market") != market or row.get("interval") != interval or row.get("symbol") not in universe:
            continue
        if row.get("richness_level") not in {"L2_REAL_ORDERFLOW", "L3_FULL_MICROSTRUCTURE"}:
            continue
        try:
            last = row["max_ts"]
            synced = datetime.fromisoformat(row["synced_utc"])
            if (type(last) is int and expected <= last <= now and synced.tzinfo is not None
                    and expected + _INTERVAL_SEC[interval] <= synced.timestamp() <= now):
                fresh.add(row["symbol"])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    return len(fresh) < minimum or ("BTCUSDT" if market == "crypto" else "SPY") not in fresh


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


def _continuous_crypto_clock(ts: np.ndarray, interval: str, market: str) -> bool:
    # 传统市场有休市间隔。全天市场不能把全池共同漏掉的一期并入下一期。
    if canonicalize_market(market) != "crypto":
        return True
    step = _INTERVAL_SEC.get(interval.strip().lower())
    if not step or len(ts) < 2:
        return False
    unit = 1000 if ts[0] > 10_000_000_000 else 1
    return bool(np.all(np.diff(ts) == step * unit))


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
    aligned: Mapping[str, Any] | None = None,
    pit_windows: Mapping[str, tuple[int, int | None]] | None = None,
    evidence_errors: list[str] | None = None,
) -> list[np.ndarray]:
    """按区间起点定仓。缺失估值只保留诊断曲线，正式检验须核对证据。"""
    if target_len <= 1 or not panel:
        return []
    aligned = _align_universe_panel(panel) if aligned is None else aligned
    if not aligned.get("ok"):
        return []
    ts = aligned["ts"]
    prices = aligned["close_ff"]
    active = aligned["tradable_mask"].copy()
    if pit_windows:
        for j, symbol in enumerate(aligned["symbols"]):
            lo, hi = pit_windows.get(symbol, (0, None))
            active[:, j] &= ts >= (lo or 0)
            if hi:
                active[:, j] &= ts <= hi

    # 逐根曲线从索引 26 记录当根收益。降采样曲线从 26 的净值开始做差分。
    st = max(1, int(stride))
    start = len(ts) - 1 - target_len if st == 1 else 26
    if start < 0 or len(ts) - 1 <= start:
        return []
    entry = active[:-1]
    paired = entry & active[1:]
    returns = np.zeros_like(prices[1:])
    returns[paired] = prices[1:][paired] / prices[:-1][paired] - 1.0
    ew = returns.sum(axis=1) / np.maximum(entry.sum(axis=1), 1)

    lb = max(4, int(lookback))
    weights = np.zeros_like(returns)
    if len(entry) > lb:
        known = entry[lb:] & entry[:-lb]
        move = prices[lb:-1] - prices[: -1 - lb]
        weights[lb:] = np.where(known, np.sign(move), 0.0) / np.maximum(known.sum(axis=1, keepdims=True), 1)
    turnover = np.abs(np.diff(weights, axis=0, prepend=np.zeros_like(weights[:1]))).sum(axis=1)
    trend = np.sum(weights * returns, axis=1) - turnover * max(0.0, float(fee_bps)) * 1e-4
    paths = [_aggregate_returns_by_stride(r[start:], st) for r in (ew, trend)]
    if any(len(r) != target_len for r in paths):
        return []
    if evidence_errors is not None:
        # 对齐时若整根因可观察资产不足被删除，跨越该缺口的收益也没有逐期凭据。
        timeline = set(ts)
        if any(ts[start] < bar["t"] < ts[-1] and bar["t"] not in timeline
               for rows in panel.values() for bar in rows):
            evidence_errors.append("BENCHMARK_TIMELINE_MISMATCH")
        if np.any(entry[start:] & ~paired[start:]):
            evidence_errors.append("BENCHMARK_MISSING_HELD_RETURN")
        if np.any(~entry[start:].any(axis=1)) or any(not np.isfinite(r).all() for r in paths):
            evidence_errors.append("BENCHMARK_UNAVAILABLE")
        if any(np.ptp(r) == 0 for r in paths):
            evidence_errors.append("BENCHMARK_NO_VARIATION")
    return paths


_TRIAL_KEYS = ("generation", "cumulative_trials", "effective_trials")


def _trial_scope(key: str, synthetic: bool) -> str:
    return hashlib.sha256(f"{key}:{synthetic}".encode()).hexdigest()[:16]


def _report_scope(row: dict) -> str | None:
    if not row.get("market") or not row.get("interval"):
        return None
    synthetic = (row.get("warehouse") or {}).get("synthetic", row.get("synthetic", False))
    return _trial_scope(f"{row['market']}:{row['interval']}", bool(synthetic))


def _trial_receipt(ledger: dict) -> dict:
    """同一试验数也可能发生证据撤销。旁证只保存计数和输入、撤销历史的摘要。"""
    fields = ("last_data_snapshot_ids", "last_validation_ids", "invalidated_inputs", "invalidated_run_ids")
    if "tested_inputs" in ledger:  # 升级前的旁证只覆盖以上四项
        fields += ("tested_inputs",)
    evidence = json.dumps([ledger.get(key) for key in fields], sort_keys=True, separators=(",", ":"))
    return {**{key: ledger[key] for key in _TRIAL_KEYS},
            "evidence": hashlib.sha256(evidence.encode()).hexdigest()}


_CONFIG_REVISION_KEY = uuid.uuid4().bytes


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
        kill_switch_path: Path | None = None,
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
        self.runtime_dir = Path(runtime_config_path).resolve().parent if runtime_config_path else self.base_dir.parent
        self.kill_switch_path = Path(kill_switch_path) if kill_switch_path else self.runtime_dir / "KILL_SWITCH"

        self.config_path = self.base_dir / "ai_dispatcher_config.json"
        self.state_path = self.base_dir / "ai_dispatcher_state.json"
        self.evolution_path = self.base_dir / "ai_evolution_ledger.json"
        self.trial_floor_path = self.base_dir / "ai_evolution_trial_floor.json"
        self.asymmetric_scheduler = AsymmetricFactorScheduler(
            ledger_path=self.base_dir / "asymmetric_evolution_ledger.json"
        )

        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._daemon_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None

        self._config, _ = self._display_config()
        self._running: bool = False
        self._active_run: dict[str, Any] | None = None
        self._last_check: dict[str, Any] | None = None
        self._load_evidence()
        self._next_auto_ts: float = 0.0
        self._auto_market_cursor = self._evolution["generation"] % 2
        # 启动时立即对历史账本执行 Fail-Closed 退化旧冠军重审清理（保留全部原始备份不删历史）
        self.audit_legacy_champions(persist=self.evolution_path.exists())

    def _check_progress(self, ledger: dict) -> None:
        old = self._committed_evolution
        if (any(ledger[k] < old[k] for k in _TRIAL_KEYS)
                or not set(old["invalidated_run_ids"]).issubset(ledger["invalidated_run_ids"])
                or not old["last_data_snapshot_ids"].keys() <= ledger["last_data_snapshot_ids"].keys()
                or any(not records.items() <= ledger["tested_inputs"].get(scope, {}).items()
                       for scope, records in old["tested_inputs"].items())
                or any(not set(ids).issubset(ledger["invalidated_inputs"].get(scope, []))
                       for scope, ids in old["invalidated_inputs"].items())):
            raise ValueError("进化账本不得回退已记录的试验或撤销历史")

    def _read_storage(self):
        return tuple(p.read_bytes() if p.exists() else None for p in (
            self.evolution_path, self.trial_floor_path, self.state_path,
        ))

    def _load_evidence(self, *, refresh: bool = False) -> None:
        """同锁读取总账与旁证，完整验收前不得替换当前可信状态。"""
        with FileLock(self.evolution_path.with_suffix(".lock")):
            raw, receipt, state = self._read_storage()
        if refresh:
            previous = self._loaded_evolution, self._loaded_floor, self._loaded_state
            if (raw, receipt, state) == previous:
                return
            if self._running or any(old is not None and new is None for old, new in zip(previous, (raw, receipt, state))):
                raise ValueError("执行中账本变化或原有记录丢失")
        try:
            saved_state = json.loads(state) if state is not None else {}
            evo_raw = json.loads(raw) if raw is not None else {}
            floor = json.loads(receipt) if receipt is not None else {}
        except ValueError as exc:
            raise ValueError("进化账本或旁证损坏") from exc
        if (not isinstance(saved_state, dict)
                or not isinstance(saved_state.get("history", []), list)
                or any(not isinstance(row, dict) for row in saved_state.get("history", []))
                or not isinstance(saved_state.get("latest_report"), (dict, type(None)))):
            raise ValueError("历史报告损坏，无法核实进化账本")
        if raw is not None:
            if (not isinstance(evo_raw, dict)
                    or any(type(evo_raw.get(k)) is not int or evo_raw[k] < 0 for k in ("generation", "cumulative_trials"))
                    or type(evo_raw.get("effective_trials", 0)) not in (int, float)
                    or not 0 <= evo_raw.get("effective_trials", 0) < math.inf):
                raise ValueError("进化账本计数无效，禁止从零重启")
        elif saved_state.get("latest_report") or saved_state.get("history"):
            raise ValueError("已有历史研究但缺失进化账本，禁止从零重启")
        pending = dict(evo_raw.get("pending_llm_experiments") or {})
        legacy = evo_raw.get("pending_llm_experiment")
        if isinstance(legacy, dict) and legacy.get("source_scope") and legacy.get("observed_until"):
            pending.setdefault(legacy["source_scope"], legacy)
            legacy = None
        revoked_runs = evo_raw.get("invalidated_run_ids", [])
        if (not isinstance(evo_raw.get("invalidated_inputs", {}), dict)
                or not isinstance(revoked_runs, list) or not all(isinstance(x, str) and x for x in revoked_runs)):
            raise ValueError("进化账本失效记录损坏")
        revoked = dict(evo_raw.get("invalidated_inputs", {}))
        tested = evo_raw.get("tested_inputs", {})
        if not isinstance(tested, dict) or any(
            not scope or not isinstance(records, dict)
            or any(not key or (proof is not None and (not isinstance(proof, str) or not proof))
                   for key, proof in records.items())
            for scope, records in tested.items()
        ):
            raise ValueError("进化账本已试快照记录损坏")
        for scope, ids in revoked.items():
            if isinstance(ids, str):
                revoked[scope] = [ids]
            elif not isinstance(ids, list) or not all(isinstance(x, str) and x for x in ids):
                raise ValueError("进化账本失效记录损坏")
        evolution: dict[str, Any] = {
            "generation": int(evo_raw.get("generation") or 0),
            "cumulative_trials": int(evo_raw.get("cumulative_trials") or 0),
            "effective_trials": float(evo_raw.get("effective_trials") or evo_raw.get("cumulative_trials") or 0.0),
            "champions": dict(evo_raw.get("champions") or {}),
            "dethroned_legacy_champions": list(evo_raw.get("dethroned_legacy_champions") or []),
            "dethroned_degenerate_incumbent": bool(evo_raw.get("dethroned_degenerate_incumbent", False)),
            "failed_fingerprints": list(evo_raw.get("failed_fingerprints") or [])[-80:],
            "promotions": list(evo_raw.get("promotions") or [])[-20:],
            "pending_llm_experiment": legacy,  # 无来源的旧记录仅留档
            "pending_llm_experiments": pending,
            "quarantined_llm_experiments": dict(evo_raw.get("quarantined_llm_experiments") or {}),
            "llm_experiments_tested": int(evo_raw.get("llm_experiments_tested") or 0),
            "last_data_snapshot_ids": dict(evo_raw.get("last_data_snapshot_ids") or {}),
            "last_validation_ids": dict(evo_raw.get("last_validation_ids") or {}),
            "tested_inputs": tested,
            "invalidated_inputs": revoked,
            "invalidated_run_ids": revoked_runs,
        }
        latest = saved_state.get("latest_report")
        history = saved_state.get("history", [])[-20:]
        # 旧摘要没有快照号，只能凭本次报告的同一运行编号补齐关联。
        if latest and latest.get("run_id") and latest.get("data_snapshot_id"):
            for row in history:
                if row.get("run_id") == latest["run_id"]:
                    row.setdefault("data_snapshot_id", latest["data_snapshot_id"])
        # 独立保存的报告是已花预算的下界。旧版没有计数字段的摘要不增加试验数。
        if "trial_floor_version" in evo_raw:
            if (evo_raw["trial_floor_version"] != 2 or "effective_trials" not in evo_raw
                    or floor != _trial_receipt(evo_raw)):
                raise ValueError("进化账本与试验计数或撤销旁证不符")
        elif receipt is not None and (
                not isinstance(floor, dict) or set(floor) != set(_TRIAL_KEYS) or raw is None):
            raise ValueError("进化账本与试验计数记录不完整")
        for row in [*history, (latest or {}).get("evolution", {}), floor]:
            for key in _TRIAL_KEYS:
                if isinstance(row, dict) and key in row:
                    value = row[key]
                    if type(value) not in (int, float) or not 0 <= value <= evo_raw.get(key, evolution[key]):
                        raise ValueError("进化账本计数与历史报告不符，禁止回退试验预算")
        # 旧账只有最近一次的验证号，须在报告滚出历史窗口前留存所有可定位的旧输入。
        if "tested_inputs" not in evo_raw:
            for scope, key in evolution["last_data_snapshot_ids"].items():
                if key and ":" not in scope:
                    tested.setdefault(scope, {})[key] = evolution["last_validation_ids"].get(scope)
            for row in [latest or {}, *history]:
                scope = _report_scope(row)
                if scope and row.get("data_snapshot_id"):
                    key = row["data_snapshot_id"]
                    proof = None
                    if (row is latest and (row.get("warehouse") or {}).get("synthetic") is not None
                            and evolution["last_data_snapshot_ids"].get(f"{row['market']}:{row['interval']}") == key):
                        proof = evolution["last_validation_ids"].get(scope)
                    tested.setdefault(scope, {}).setdefault(key, proof)
            for market, item in evolution["champions"].items():
                if isinstance(item, dict) and item.get("data_snapshot_id"):
                    tested.setdefault(_trial_scope(market, False), {}).setdefault(item["data_snapshot_id"], None)
            for scope, item in pending.items():
                if isinstance(item, dict) and item.get("source_snapshot_id"):
                    tested.setdefault(scope, {}).setdefault(item["source_snapshot_id"], None)
        if refresh:
            self._check_progress(evolution)
        self._loaded_evolution, self._loaded_floor, self._loaded_state = raw, receipt, state
        self._latest_report, self._history = latest, history
        self._evolution = evolution
        self._committed_evolution = copy.deepcopy(evolution)
        self._ledger_blocked = False

    def _refresh_evidence(self) -> None:
        try:
            self._load_evidence(refresh=True)
        except (OSError, ValueError, TypeError, RuntimeError):
            self._ledger_blocked = True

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
                    self._save_evolution()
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
            "use_llm": False,
            "auto_propose_if_pass": True,
            "allow_factor_incubation": True,
            "auto_shadow_sync": False,
            "auto_approve_research": False,
            "cross_asset_hard_gate": True,
        }

    def _read_config_locked(self, expected_revision: str | None = None) -> tuple[dict[str, Any], str]:
        """仅兼容未启用任何权限的旧版设置。缺失的授权不得自动补开。"""
        cfg = self._default_config()
        try:
            data = self.config_path.read_bytes()
        except FileNotFoundError:
            data = None
        if data is not None:
            try:
                raw = parse_strict_json(data)
            except (ValueError, RecursionError):
                raise RuntimeConfigConflict("科研调度配置无法确认") from None
            if not isinstance(raw, dict):
                raise RuntimeConfigConflict("科研调度配置无法确认")
            flags = {k for k, v in cfg.items() if isinstance(v, bool)}
            legacy = {"market_mode", "interval", "limit", "cycle_minutes", "auto_enabled", "use_llm", "auto_sync_if_stale"}
            if ({"market_mode", "interval"} <= raw.keys() <= legacy
                    and ("auto_enabled" in raw or "use_llm" in raw)
                    and raw["market_mode"] in ("tradfi", "tradfi_50", "crypto", "crypto_broad", "both")
                    and raw["interval"] in ("5m", "15m", "1h", "4h", "1d")
                    and ("limit" not in raw or type(raw["limit"]) is int and 500 <= raw["limit"] <= 5000)
                    and ("cycle_minutes" not in raw or type(raw["cycle_minutes"]) is int and 10 <= raw["cycle_minutes"] <= 1440)
                    and all(raw[k] is False for k in flags & raw.keys())):
                cfg.update({k: False for k in flags if k != "cross_asset_hard_gate"})
            elif any(not isinstance(raw.get(k, False) if k == "auto_approve_research" else raw.get(k), bool) for k in flags):
                raise RuntimeConfigConflict("科研调度开关缺失或无效")
            cfg.update({k: raw[k] for k in cfg if k in raw})
        # 版本不外发路径、配置原文或固定指纹。每次写入添加随机值，撤销再恢复也使旧窗口失效。
        tag = hashlib.blake2s(key=_CONFIG_REVISION_KEY, digest_size=16)
        tag.update(str(self.config_path.resolve()).encode())
        tag.update(data or b"")
        revision = tag.hexdigest()
        if expected_revision is not None and revision != expected_revision:
            raise RuntimeConfigConflict("科研调度配置已变化，请刷新后重试")
        return cfg, revision

    def _current_config(self, expected_revision: str | None = None) -> tuple[dict[str, Any], str]:
        try:
            with FileLock(self.config_path.with_suffix(".lock")):
                return self._read_config_locked(expected_revision)
        except OSError:
            raise RuntimeConfigConflict("科研调度配置暂不可用") from None

    def _display_config(self) -> tuple[dict[str, Any], str]:
        try:
            return self._current_config()
        except RuntimeConfigConflict:
            return self._default_config(), ""

    def _check_start_allowed(self) -> None:
        try:
            self.kill_switch_path.stat()
        except FileNotFoundError:
            return
        except OSError:
            raise RuntimeConfigConflict("无法确认急停状态") from None
        raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")

    def update_config(self, patch: dict[str, Any], *, expected_revision: str | None = None) -> dict[str, Any]:
        with self._lock, FileLock(self.config_path.with_suffix(".lock")):
            cfg, revision = self._read_config_locked(expected_revision)
            enabling = False
            for key, default in self._default_config().items():
                if key in patch and isinstance(default, bool):
                    if not isinstance(patch[key], bool):
                        raise ValueError("科研调度开关必须是布尔值")
                    if key in ("auto_enabled", "use_llm", "auto_approve_research") and patch[key] and not cfg[key]:
                        enabling = True
                    cfg[key] = patch[key]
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

            def confirm_write() -> None:
                self._read_config_locked(revision)
                if enabling:
                    self._check_start_allowed()

            atomic_write_json(self.config_path, {**cfg, "_write_id": uuid.uuid4().hex}, before_replace=confirm_write)
            self._config = cfg
            if cfg["auto_enabled"]:
                self._next_auto_ts = time.time() + cfg["cycle_minutes"] * 60.0
                self.start_daemon()
            else:
                self._next_auto_ts = 0.0
            return dict(cfg)

    def _save_evolution(self, *, commit_guard: Callable[[], None] | None = None) -> None:
        with self._lock:
            try:
                with FileLock(self.evolution_path.with_suffix(".lock")):
                    current = self.evolution_path.read_bytes() if self.evolution_path.exists() else None
                    floor = self.trial_floor_path.read_bytes() if self.trial_floor_path.exists() else None
                    if self._ledger_blocked or current != self._loaded_evolution or floor != self._loaded_floor:
                        raise RuntimeError("进化账本已变化，请重新读取后再评估")
                    self._check_progress(self._evolution)
                    atomic_write_json(self.evolution_path, {**self._evolution, "trial_floor_version": 2},
                                      before_replace=commit_guard)
                    atomic_write_json(self.trial_floor_path, _trial_receipt(self._evolution))
                    self._loaded_evolution = self.evolution_path.read_bytes()
                    self._loaded_floor = self.trial_floor_path.read_bytes()
                    self._committed_evolution = copy.deepcopy(self._evolution)
            except RuntimeConfigConflict:
                self._evolution = copy.deepcopy(self._committed_evolution)
                raise
            except Exception:
                self._evolution = copy.deepcopy(self._committed_evolution)
                self._ledger_blocked = True
                raise

    def _save_state(self, *, commit_guard: Callable[[], None] | None = None) -> None:
        with self._lock:
            payload = {
                "updated_utc": _utc_now_iso(),
                "latest_report": copy.deepcopy(self._latest_report),
                "history": copy.deepcopy(self._history[-20:]),
            }
            try:
                with FileLock(self.evolution_path.with_suffix(".lock")):
                    if self._ledger_blocked or self._read_storage() != (
                            self._loaded_evolution, self._loaded_floor, self._loaded_state):
                        raise RuntimeError("进化账本或报告已变化，拒绝覆盖")
                    atomic_write_json(self.state_path, payload, before_replace=commit_guard)
                    self._loaded_state = self.state_path.read_bytes()
            except RuntimeConfigConflict:
                raise
            except Exception:
                self._ledger_blocked = True
                raise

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
            before = self._last_check
            try:
                with self._lock:
                    cfg, revision = self._current_config()
                    enabled = cfg["auto_enabled"]
                    cycle_sec = max(600.0, float(cfg["cycle_minutes"]) * 60.0)
                    busy = self._running
                    planned = self._next_auto_ts
                    due = enabled and (not busy) and time.time() >= planned
                if due:
                    from quant_system.dashboard.autopilot_orchestrator import research_timer_guard

                    guard = research_timer_guard(self.runtime_config_path, self.runtime_dir)
                    try:
                        self.run_cycle_sync(trigger="scheduled_autopilot", honor_timer=True,
                                            expected_revision=revision, commit_guard=guard)
                    finally:
                        with self._lock:
                            if self._next_auto_ts == planned and not self._running:
                                self._next_auto_ts = time.time() + cycle_sec
            except Exception as exc:
                with self._lock:
                    if not self._running and self._last_check is before:
                        self._last_check = {
                            "finished_utc": _utc_now_iso(), "trigger": "scheduled_autopilot",
                            "status": "blocked" if isinstance(exc, RuntimeConfigConflict) else "failed",
                        }
            self._stop_evt.wait(10.0)

    # ------------------------------------------------------------------
    # 状态快照（供前端实时 1.5s 轮询）
    # ------------------------------------------------------------------
    def get_status(self) -> dict[str, Any]:
        edfs_status: dict[str, Any] = {}
        try:
            from quant_system.research_os.edfs import create_default_edfs_scheduler

            from quant_system.dashboard.autopilot_orchestrator import peek_existing_orchestrator

            owner = peek_existing_orchestrator(self.runtime_config_path)
            queue = getattr(owner, "edfs_scheduler", None)
            edfs_status = (queue if queue is not None else create_default_edfs_scheduler()).get_status()
        except Exception:
            edfs_status = {}
        with self._lock:
            self._refresh_evidence()
            cfg, revision = self._display_config()
            active = dict(self._active_run) if self._active_run else None
            latest = dict(self._latest_report) if self._latest_report else None
            hist = list(self._history[-12:])
            # 版本收据仅用于本地复核，不随状态接口或候选配方外发。
            evolution = dict(self._evolution)
            evolution.pop("tested_inputs", None)
            evolution.pop("quarantined_llm_experiments", None)
            evolution["pending_llm_experiments"] = {
                key: {k: v for k, v in item.items() if k not in ("source_evidence", "source_snapshot_id")}
                for key, item in evolution["pending_llm_experiments"].items() if isinstance(item, dict)
            }
            # 保留原报告用于审计，当前状态不得把失效证据继续显示为通过。
            invalid = self._evolution["invalidated_inputs"]
            invalid_runs = set(self._evolution["invalidated_run_ids"])

            def revoked(row: dict) -> bool:
                if self._ledger_blocked or row.get("run_id") in invalid_runs:
                    return True
                scope = _report_scope(row)
                snapshot = row.get("data_snapshot_id")
                if scope:
                    return snapshot in invalid.get(scope, [])
                return any(snapshot in ids for ids in invalid.values())

            if self._ledger_blocked:
                evolution.update(champions={}, pending_llm_experiments={})
            if latest and revoked(latest):
                if latest.get("run_id"):
                    invalid_runs.add(latest["run_id"])
                latest = copy.deepcopy(latest)
                latest["requires_revalidation"] = True
                latest.setdefault("evolution", {}).update(
                    promoted=False, champion=None, promotion_tier="REVALIDATION_REQUIRED",
                    verdict_cn="验证凭证已变更，旧结果仅供审计",
                )
                opt = latest.setdefault("cta_optimization", {})
                opt["passed_oos_gate"] = False
                opt.setdefault("scientific_validation_gates", {}).update(
                    all_passed=False, bar_availability={"verified": False},
                )
            elif latest and (latest.get("evolution") or {}).get("champion"):
                champion = latest["evolution"]["champion"]
                key = f"{latest.get('market')}:{latest.get('interval')}"
                if champion.get("data_snapshot_id") in invalid.get(_trial_scope(key, False), []):
                    latest["evolution"] = dict(latest["evolution"], champion=None)
            hist = [dict(row, passed_oos_gate=False, requires_revalidation=True)
                    if revoked(row) else row for row in hist]
            next_in_sec = max(0, int(self._next_auto_ts - time.time())) if (cfg.get("auto_enabled") and self._next_auto_ts > 0) else None
            return {
                "ok": not self._ledger_blocked and bool(revision),
                "running": self._running,
                "config": cfg,
                "config_valid": bool(revision),
                "config_revision": revision,
                "next_auto_in_sec": next_in_sec,
                "last_check": dict(self._last_check) if self._last_check else None,
                "active_run": active,
                "latest_report": latest,
                "evolution": evolution,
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
        """定时任务按轮次切换市场，手动调用沿用原代数顺序。

        返回: (primary_market, db_market, resolved_interval)
        """
        valid_ivs = {"5m", "15m", "1h", "4h", "1d"}
        explicit_iv = str(interval_override).strip().lower() if interval_override else ""
        has_explicit_iv = explicit_iv in valid_ivs
        with self._lock:
            auto = trigger in {"scheduled_autopilot", "autopilot_center"}
            gen_cursor = self._auto_market_cursor if auto else self._evolution["generation"]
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
                if has_explicit_iv and not auto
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

    def _authorize_run(
        self, use_llm: bool | None, force_sync: bool, expected_revision: str | None,
        commit_guard: Callable[[], None] | None = None,
    ) -> tuple[bool, Callable[[], None]]:
        if not isinstance(force_sync, bool) or (use_llm is not None and not isinstance(use_llm, bool)):
            raise ValueError("同步和模型开关必须是布尔值")
        cfg, revision = self._current_config(expected_revision)
        self._check_start_allowed()
        if use_llm and not cfg["use_llm"]:
            raise RuntimeConfigConflict("模型调用未获授权")
        self._config = cfg

        def guard() -> None:
            # 不在配置锁内等待外部核验，返回后再复查用户是否已经撤销。
            if commit_guard is not None:
                commit_guard()
            self._current_config(revision)
            self._check_start_allowed()

        return cfg["use_llm"] if use_llm is None else use_llm, guard

    def run_now_async(
        self,
        *,
        market: str | None = None,
        interval: str | None = None,
        force_sync: bool = False,
        use_llm: bool | None = None,
        trigger: str = "manual_one_click",
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        if expected_revision is not None and use_llm is None:
            raise ValueError("条件启动必须显式指定模型开关")
        already_run_id: str | None = None
        with self._lock:
            enabled, guard = self._authorize_run(use_llm, force_sync, expected_revision)
            if self._running and self._active_run is not None:
                already_run_id = str(self._active_run["run_id"])
            else:
                self._refresh_evidence()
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
            result = None
            error = None
            try:
                guard()
                result = self._execute_cycle_internal(
                    commit_guard=guard,
                    run_id=run_id,
                    market_mode=mkt_mode,
                    interval=interval,
                    force_sync=force_sync,
                    use_llm=enabled,
                    trigger=trigger,
                )
            except Exception as exc:
                error = exc
            finally:
                self._finish_check(result, error)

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
        honor_timer: bool = False,
        commit_guard: Callable[[], None] | None = None,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running and self._active_run is not None:
                return {"ok": False, "error": "LLM大模型中央调度台正在执行中，请稍候完成当前轮次"}
            enabled, guard = self._authorize_run(use_llm, force_sync, expected_revision, commit_guard)
            planned = self._next_auto_ts
            if honor_timer and (not self._config["auto_enabled"] or time.time() < planned):
                return {"ok": True, "idle": True, "not_due": True}
            self._refresh_evidence()
            run_id = f"ros-auto-{uuid.uuid4().hex[:8]}"
            mkt_mode = market or str(self._config.get("market_mode", "tradfi"))
            _pm, _dbm, resolved_iv = self._resolve_domain_profile(
                market_mode=mkt_mode,
                interval_override=interval,
                trigger=trigger,
            )
            self._running = True
            self._active_run = self._init_run_skeleton(run_id=run_id, market=mkt_mode, interval=resolved_iv, trigger=trigger)
        result = None
        error = None
        try:
            guard()
            result = self._execute_cycle_internal(
                commit_guard=guard if enabled or expected_revision is not None or commit_guard is not None else None,
                run_id=run_id,
                market_mode=mkt_mode,
                interval=interval,
                force_sync=force_sync,
                use_llm=enabled,
                trigger=trigger,
            )
            return result
        except Exception as exc:
            error = exc
            raise
        finally:
            with self._lock:
                if honor_timer and self._next_auto_ts == planned:
                    self._next_auto_ts = time.time() + self._config["cycle_minutes"] * 60.0
                self._finish_check(result, error)

    def _finish_check(self, result: dict | None, error: Exception | None) -> None:
        """只记本进程的检查进度。跳过、拦截或失败不得冒充一次完整研究。"""
        with self._lock:
            self._running = False
            active = self._active_run or {}
            result = result or {}
            finished = _utc_now_iso()
            if error is not None or not result.get("ok"):
                status = "blocked" if isinstance(error, RuntimeConfigConflict) else "failed"
                active.update(status="failed", finished_utc=finished)
                for stage in active.get("stages", []):
                    if stage["status"] == "running":
                        stage.update(status="failed", summary_cn="执行受阻" if status == "blocked" else "执行失败")
            elif result.get("requires_revalidation"):
                status = "revalidation"
            elif result.get("stale"):
                status = "stale"
            elif result.get("idle"):
                status = "unchanged"
            else:
                status = "completed"
            self._last_check = {
                "status": status, "finished_utc": finished, "trigger": active.get("trigger"),
                "market": result.get("market") or active.get("market_mode"),
                "interval": result.get("interval") or active.get("interval"),
            }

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
            # 中间行情、复权或成交量修订都会改变试验输入。
            "symbols": panel,
        }
        return hashlib.sha256(
            json.dumps(snap_desc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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
        scheduled: bool = False,
        check_active: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Stage 1: 富数据仓自检、按需补仓、快照指纹与数据完整性体检。"""
        s1_t0 = time.time()
        self._set_stage("warehouse", "running", f"巡检 {primary_market.upper()} DuckDB 富数据仓…")
        synced_flag = False
        def minimum(pool: str) -> int:
            return {"tradfi_50": 20, "crypto_broad": 16}.get(pool, 4)

        pools = [(primary_market, db_market, interval)]
        if market_mode == "both":
            other = "tradfi" if db_market == "crypto" else "crypto"
            pools.append((self._config[f"{other}_market_pool"], other, self._config[f"{other}_interval"]))
        for pool, market, iv in pools:
            if not force_sync:
                if not auto_sync:
                    continue
                status = get_warehouse_status(market=market, interval=iv, db_path=self.warehouse_path)
                if not _warehouse_is_stale(status.get("datasets") or [], pool, market, iv, minimum(pool), int(time.time())):
                    continue
            if check_active:
                check_active()
            try:
                res = run_warehouse_sync_service(
                    market=pool, interval=iv, target_bars=max(3000, limit),
                    include_derivatives=True, warehouse_path=self.warehouse_path,
                )
                if pool == primary_market:
                    synced_flag = bool(res.get("ok"))
            except RuntimeConfigConflict:
                raise
            except Exception as exc:  # noqa: BLE001
                self._record_stage_warning(stage_warnings, "warehouse_sync", exc)
            if check_active:
                check_active()

        # 一次定时研究只使用这个时点之前收到的终版。入库日志仅决定要不要补行情。
        if scheduled and auto_sync and synced_flag:
            # 写库收据向上取整到秒，等它确实可见，不能把查询时间推到未来。
            now = time.time()
            self._stop_evt.wait(math.ceil(now) - now)
            if check_active:
                check_active()
        cutoff = int(time.time()) if scheduled else None
        expected = _last_closed_open(db_market, interval, cutoff) if cutoff is not None else None

        def load_pool(pool: str):
            rows, meta = resolve_universe_panel(
                market=pool, interval=interval, limit=limit, warehouse_path=self.warehouse_path,
                allow_synthetic_fallback=cutoff is None and pool == db_market,
                **({"as_of_ts": cutoff} if cutoff is not None else {}),
            )
            if cutoff is not None:
                rows = {
                    symbol: bars for symbol, bars in rows.items()
                    if bars and bars[-1]["t"] == expected and not has_synthetic_bars(bars)
                }
            return rows, meta

        effective_primary_market = primary_market
        panel, panel_meta = load_pool(primary_market)
        fallback_threshold = minimum(primary_market) if market_mode == "both" else 4
        pool_fallback = primary_market != db_market and len(panel) < fallback_threshold
        if pool_fallback:
            effective_primary_market = db_market
            self._record_stage_warning(
                stage_warnings, "warehouse_pool_fallback",
                f"{primary_market} ({interval}) 可用标的仅 {len(panel)} 只，回退至 {db_market} 核心池",
            )
            panel, panel_meta = load_pool(db_market)
        if cutoff is not None and (len(panel) < 4 or not panel.get(anchor_sym) or panel_meta.get("is_synthetic_fallback")):
            return {"stale": True}
        rich_info = panel_meta.get("richness") or {}
        anchor_bars, anchor_meta = resolve_research_candles(
            market=effective_primary_market,
            symbol=anchor_sym,
            interval=interval,
            limit=limit,
            candles_override=panel.get(anchor_sym),
            warehouse_path=self.warehouse_path,
        )
        # 独立补取的基准也参与训练和切分。仅补充指纹输入，不改变候选池。
        snapshot_panel = panel
        if anchor_bars != panel.get(anchor_sym):
            snapshot_panel = {**panel, f"@anchor:{anchor_sym}": anchor_bars}
        data_snapshot_id = self._build_panel_snapshot_id(db_market, interval, snapshot_panel)
        s1_ms = int((time.time() - s1_t0) * 1000)
        synthetic_data = bool(panel_meta.get("is_synthetic_fallback") or anchor_meta.get("is_synthetic_fallback"))
        integrity_audit = audit_panel_data_integrity(
            panel,
            market=db_market,
            interval=interval,
            db_path=(self.warehouse_path if (not synthetic_data and isinstance(self.warehouse_path, Path)) else None),
        )
        return {
            "synced_flag": synced_flag,
            "as_of_ts": cutoff,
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

    def _load_blind_panel(self, panel, market: str, interval: str, limit: int, *, as_of_ts: int | None = None):
        """按固定顺序冻结盲测输入，直到配方冻结后才计算盲测表现。"""
        universe = TRADFI_BROAD_50_UNIVERSE if market == "tradfi" else CRYPTO_BROAD_36_UNIVERSE
        used = {str(s).upper() for s in panel}
        extra = [s for s in universe if s.upper() not in used]
        opposite = "crypto" if market == "tradfi" else "tradfi"
        other = CRYPTO_RICH_UNIVERSE if opposite == "crypto" else TRADFI_RICH_UNIVERSE
        for venue, symbols, minimum in ((market, extra, 6 if market == "tradfi" else 4), (opposite, other, 3)):
            if not symbols:
                continue
            loaded = load_rich_bars_many(venue, list(symbols), interval=interval, limit=limit,
                                         db_path=self.warehouse_path, as_of_ts=as_of_ts)
            eligible = {s: rows for s, rows in loaded.items() if len(rows) >= 160
                        and (as_of_ts is None or not has_synthetic_bars(rows))}
            if len(eligible) >= minimum:
                return venue, eligible
        return None

    def _execute_cycle_internal(
        self,
        *,
        commit_guard: Callable[[], None] | None = None,
        run_id: str,
        market_mode: str,
        interval: str | None,
        force_sync: bool,
        use_llm: bool,
        trigger: str,
    ) -> dict[str, Any]:
        t_start = time.time()
        def check_active() -> None:
            # 每个新阶段启动前核对撤回。已发生的试验仍通过原回调足额结算。
            if commit_guard is not None:
                commit_guard()

        if self._ledger_blocked:
            raise RuntimeError("进化账本未确认，请核对后重新加载调度器")
        stage_warnings: list[dict[str, str]] = []
        limit = int(self._config.get("limit", 1500))
        auto_sync = bool(self._config.get("auto_sync_if_stale", True))
        auto_propose = bool(self._config.get("auto_propose_if_pass", True))

        # 两个市场各自保留数据周期。
        requested_primary_market, db_market, resolved_interval = self._resolve_domain_profile(
            market_mode=market_mode,
            interval_override=interval,
            trigger=trigger,
        )
        automatic = trigger in {"scheduled_autopilot", "autopilot_center"}
        if market_mode == "both" and automatic:
            # 空转与失败不增加试验代数，但下个周期仍要检查另一个市场。
            self._auto_market_cursor = 1 - self._auto_market_cursor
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
            # 关闭自动研究与补齐后的显式离线回放保留诊断口径，不能据此认定可交易。
            scheduled=automatic and (self._config["auto_enabled"] or auto_sync or trigger == "autopilot_center"),
            check_active=check_active,
        )
        check_active()
        if s1.get("stale"):
            self._set_stage("warehouse", "skipped", "最新收盘行情尚未收齐，本轮未试验")
            with self._lock:
                if self._active_run:
                    self._active_run.update(finished_utc=_utc_now_iso(), elapsed_sec=round(time.time() - t_start, 2))
                    for stage in self._active_run["stages"]:
                        if stage["status"] == "pending":
                            stage.update(status="skipped", summary_cn="等待新行情")
            return {
                "ok": True, "idle": True, "stale": True, "run_id": run_id, "trigger": trigger,
                "market": primary_market, "interval": interval,
                "evolution": {"promoted": False, "live_execution_enabled": False},
            }
        cutoff = {"as_of_ts": s1["as_of_ts"]} if s1.get("as_of_ts") is not None else {}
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
        evo_key = f"{primary_market}:{interval}"
        scope = _trial_scope(evo_key, synthetic_data)
        timing_inputs = {"primary": (db_market, panel)}
        if anchor_bars != panel.get(anchor_sym):
            timing_inputs["anchor"] = (db_market, {anchor_sym: anchor_bars})
        timing: dict[str, Any] = {}
        try:
            blind = self._load_blind_panel(panel, db_market, interval, limit, **cutoff)
            if blind:
                timing_inputs["blind"] = blind
        except Exception as exc:
            timing["blind"] = {"verified": False, "error": type(exc).__name__}
        # 仅核对版本和收据，不传递盲测行情、统计或结果给发现和选参。
        receipts = {}
        review_evidence: dict[str, Any] = {"anchor": "unused", "blind": "unused"}
        for name, (venue, used) in timing_inputs.items():
            try:
                proof = check_panel_timing(used, venue, interval, db_path=self.warehouse_path,
                                           include_receipts=True, **cutoff)
                receipts[name] = proof.pop("receipts_id", None)
                review_evidence[name] = {
                    "receipts_id": receipts[name], "observed_until_ns": proof.pop("observed_until_ns", None),
                }
                timing[name] = proof
            except Exception as exc:
                timing[name] = {"verified": False, "error": type(exc).__name__}
        review_until = _review_observed_until(review_evidence)
        timing_verified = (not synthetic_data and review_until is not None
                           and all(v.get("verified") is True for v in timing.values()))
        availability = {**timing, "verified": timing_verified}
        validation_id = hashlib.sha256(json.dumps(
            [availability, receipts, timing_inputs.get("blind")], sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        # 输入没变时，在模型提案和任何选参之前退出。仅保留上次完整研究报告。
        with self._lock:
            snapshots = self._evolution["last_data_snapshot_ids"]
            last = self._latest_report or {}
            if (scope not in snapshots and snapshots.get(evo_key) == data_snapshot_id
                    and last.get("market") == primary_market and last.get("interval") == interval
                    and last.get("data_snapshot_id") == data_snapshot_id
                    and (last.get("warehouse") or {}).get("synthetic") is synthetic_data):
                snapshots[scope] = data_snapshot_id
            same = bool(data_snapshot_id and snapshots.get(scope) == data_snapshot_id)
            # 只记最近一次会在 A→B→A 时重抽。旧快照缺验证号时只能复核。
            tested = self._evolution["tested_inputs"].setdefault(scope, {})
            if snapshots.get(scope):
                tested.setdefault(snapshots[scope], self._evolution["last_validation_ids"].get(scope))
            known = data_snapshot_id in tested
            invalid = self._evolution["invalidated_inputs"].get(scope, [])
            if known and data_snapshot_id not in invalid and tested[data_snapshot_id] != validation_id:
                invalid.append(data_snapshot_id)
                self._evolution["invalidated_inputs"][scope] = invalid
                # 旧摘要只有运行编号，须在另一市场覆盖最新报告之前记下关联。
                if (last.get("data_snapshot_id") == data_snapshot_id and last.get("run_id")
                        and _report_scope(last) in (scope, None)):
                    self._evolution["invalidated_run_ids"].append(last["run_id"])
                pending = self._evolution["pending_llm_experiments"]
                item = pending.get(scope)
                source = item.get("source_snapshot_id") if isinstance(item, dict) else None
                if scope in pending and (not isinstance(source, str) or source in invalid or not tested.get(source)):
                    self._evolution["quarantined_llm_experiments"][scope] = pending.pop(scope)
                previous = self._evolution["champions"].get(evo_key)
                if previous and not synthetic_data and previous.get("data_snapshot_id") in (None, data_snapshot_id):
                    self._evolution["champions"].pop(evo_key)
                    self._evolution["dethroned_legacy_champions"].append({
                        "key": evo_key, "original_record": previous, "reason": "VALIDATION_INPUT_CHANGED",
                    })
                self._save_evolution()
            # 旧因子账本原样留档。隔离受影响市场的记忆，累计检验次数仍以全局账本为准。
            memory_scope = hashlib.sha256(f"timed:{scope}:{invalid[-1] if invalid else ''}".encode()).hexdigest()[:16]
            ledger = self.base_dir / f"asymmetric_evolution_{memory_scope}.json"
            if self.asymmetric_scheduler.ledger_path != ledger:
                self.asymmetric_scheduler = AsymmetricFactorScheduler(ledger_path=ledger)
            recheck = bool(data_snapshot_id and data_snapshot_id in invalid)
            if recheck or (known and (not same or trigger in {"scheduled_autopilot", "autopilot_center"})):
                if self._active_run:
                    self._active_run.update(finished_utc=_utc_now_iso(), elapsed_sec=round(time.time() - t_start, 2))
                    for stage in self._active_run["stages"]:
                        if stage["status"] == "pending":
                            stage.update(status="skipped", summary_cn=(
                                "验证证据变化，原报告待复核，未重抽" if recheck else "数据未变化，等待新行情"
                            ))
                return {
                    "ok": True, "idle": True, "run_id": run_id, "trigger": trigger,
                    "market": primary_market, "interval": interval, "data_snapshot_id": data_snapshot_id,
                    "requires_revalidation": recheck, "bar_availability": availability,
                    "evolution": {**{k: self._evolution[k] for k in ("generation", "cumulative_trials", "effective_trials")},
                                  "scientific_gate_reasons": ["VALIDATION_INPUT_CHANGED"] if recheck else [],
                                  "promoted": False, "live_execution_enabled": False},
                }

        # --------------------------------------------------------------
        # Stage 2: 截面 × 动量 6 因子单次全量赛马（严格按 80% 样本内排序选领跑，绝不偷看 OOS）
        # --------------------------------------------------------------
        base_trials = self._evolution["cumulative_trials"]
        base_eff_trials = self._evolution["effective_trials"]
        check_active()

        def charge_trials(total: float, *, reserve: bool = False) -> None:
            """按本轮累计数逐段入账，中断时已落盘的实验不能免费重抽。"""
            with self._lock:
                self._evolution["cumulative_trials"] = base_trials + int(round(total))
                self._evolution["effective_trials"] = round(base_eff_trials + total, 4)
                self._evolution["last_data_snapshot_ids"][scope] = data_snapshot_id
                self._evolution["last_validation_ids"][scope] = validation_id
                tested.setdefault(data_snapshot_id, validation_id)
                if reserve and commit_guard is not None:
                    # 写前撤销不预扣，写后撤销保留已记次数，但不能再启动下一项。
                    self._save_evolution(commit_guard=commit_guard)
                    check_active()
                else:
                    self._save_evolution()

        cs_trials = len(CS_FACTOR_SPECS)
        charge_trials(cs_trials, reserve=True)
        s2_t0 = time.time()
        self._set_stage("cross_sectional", "running", f"一次全量计算 {cs_trials} 个截面与动量因子 (严格 80% 样本内定向与选优)…")
        best_cs: dict[str, Any] = {}
        cs_board: list[dict[str, Any]] = []
        cs_error: str | None = None

        def settled(result: dict[str, Any]) -> bool:
            return (result.get("ok") is True and result.get("settlement_complete") is True
                    and not result.get("unsettled_positions"))

        try:
            base_cs = run_cross_sectional_momentum_analysis(
                panel,
                factor_id="csmom_vol_adj",
                forward_horizon=8,
                interval=interval,
                market=db_market,
            )
            if settled(base_cs):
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
                    check_active()
                    lead_res = run_cross_sectional_momentum_analysis(
                        panel,
                        factor_id=cs_board[0]["factor_id"],
                        forward_horizon=8,
                        interval=interval,
                        market=db_market,
                    )
                    if settled(lead_res):
                        best_cs = lead_res
                        lead_sm = lead_res.get("summary") or {}
                        cs_board[0]["cs_cta_ret_pct"] = float(lead_sm.get("cta_top_total_ret_pct", 0.0))
                    else:
                        cs_error = str(lead_res.get("error") or "领先因子持仓结算未确认")
            else:
                cs_error = str(base_cs.get("error") or "截面持仓结算未确认")
        except RuntimeConfigConflict:
            raise
        except Exception as err:
            cs_error = f"{type(err).__name__}: {err}"
        if not cs_board and not cs_error:
            cs_error = "截面分析未产生有效排名"
        settlement_complete = cs_error is None
        if settlement_complete and (base_cs.get("irregular_periods") or best_cs.get("irregular_periods")):
            cs_error = "存在延迟结算，无法进行等期风险比较"
        if cs_error:
            best_cs = {}
            cs_board.clear()
        cs_leader = cs_board[0] if cs_board else {}
        top_longs = [x["symbol"] for x in (best_cs.get("latest_ranking") or [])[:3]]
        s2_ms = int((time.time() - s2_t0) * 1000)
        if cs_error:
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
        check_active()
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
        check_active()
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
        self.asymmetric_scheduler.check_history(int(is_anchor_bars[-1]["t"]), db_market, interval)
        # 档案允许人工保存且可能来自其他市场，缺少可用时点，不能反向注入自动发现。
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
                check_active()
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
            except RuntimeConfigConflict:
                raise
            except Exception as exc:  # noqa: BLE001
                self._record_stage_warning(stage_warnings, "llm_factor_mining", exc)

        check_active()
        asymmetric_res = self.asymmetric_scheduler.run_asymmetric_cycle(
            is_anchor_bars,
            commit_guard=commit_guard,
            training_only=True,
            persist_memory=timing_verified and not known,
            charge_trials=lambda n: charge_trials(cs_trials + n),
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
        check_active()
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
            if timing_verified and not known and best_factor_eval.get("ok"):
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
                            commit_guard=commit_guard,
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
        check_active()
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

        with self._lock:
            cur_champ = self._evolution.get("champions", {}).get(evo_key)

        # 固定每次可重放的候选池。上次样本外失败只作审计，禁止倒灌为本轮选参条件。
        replay_grid = [r for r in _CTA_RECIPES if _recipe_allowed_for_market(r, db_market)]
        candidates = [dict(r) for r in replay_grid]
        # 闭环 ②：将上一轮 Stage 7 LLM 审稿官提出的受控实验单自动投入本轮 Stage 6 公平验毒赛马
        with self._lock:
            # 手工重演照计试验次数，但不能消费原有提案或留下新的可继承结果。
            pending = {} if known else self._evolution["pending_llm_experiments"]
            pending_llm_exp = pending.get(scope)
            observed = (_review_observed_until(pending_llm_exp.get("source_evidence"))
                        if isinstance(pending_llm_exp, dict) else None)
            if scope in pending and (
                observed is None or pending_llm_exp.get("source_scope") != scope
                or type(pending_llm_exp.get("observed_until")) is not int
                or pending_llm_exp["observed_until"] != observed
            ):
                self._evolution["quarantined_llm_experiments"][scope] = pending.pop(scope)
                pending_llm_exp = None
        llm_dir_tested: dict[str, Any] | None = None
        if (
            isinstance(pending_llm_exp, dict)
            and not synthetic_data
            and observed is not None and observed < cutoff
            and pending_llm_exp.get("id")
            and _recipe_allowed_for_market(pending_llm_exp, db_market)
        ):
            llm_cand = dict(pending_llm_exp)
            llm_cand.pop("source_scope")
            llm_cand.pop("observed_until")
            llm_cand.pop("source_evidence")
            llm_cand.pop("source_snapshot_id", None)
            if not any(c.get("id") == llm_cand.get("id") for c in candidates):
                candidates.insert(0, llm_cand)
                llm_dir_tested = llm_cand

        best_recipe = candidates[0]
        best_cta: dict[str, Any] = {}
        best_is_score = -1e9
        recipe_leaderboard: list[dict[str, Any]] = []
        candidate_return_series: list[tuple[str, np.ndarray]] = []
        axis = aligned["ts"]
        sample_step = max(1, int(math.ceil((len(axis) - 26) / 280)))
        expected_times = list(axis[26::sample_step])
        if expected_times and expected_times[-1] != axis[-1]:
            expected_times.append(axis[-1])
        candidate_times_match = bool(expected_times)
        candidate_marks_valid = True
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
        charged_before = cs_trials + factor_round_trials
        replay_spent = 0.0

        def charge_replay(count: float, *, reserve: bool = False) -> None:
            nonlocal replay_spent
            replay_spent += count
            charge_trials(charged_before + replay_spent, reserve=reserve)

        def reserve_replay(count: float) -> None:
            charge_replay(count, reserve=True)

        check_active()
        try:
            with account_nested_trials(charge_replay, commit_guard, reserve=reserve_replay):
                incremental = prepare_incremental_audits(
                    panel, aligned["ts"][aligned["ts"] < cutoff], replay_grid, db_market, interval, crypto_pit_wins,
                )
        except RuntimeConfigConflict:
            raise
        except Exception as exc:
            if self._ledger_blocked:
                raise
            self._record_stage_warning(stage_warnings, "incremental_audit", type(exc).__name__)
            incremental = dict(status="error", by_recipe={}, trials=0)
        # 回调与汇总是同一批试验，成功时不得相加，中断时也不退还已完成部分。
        incremental["trials"] = max(incremental["trials"], replay_spent)
        factor_round_trials += incremental["trials"]
        round_trials_cta = len(candidates) + cs_trials
        round_trials_factor = float(factor_round_trials)
        round_trials = int(round(round_trials_cta + round_trials_factor))
        if commit_guard is None:
            charge_trials(round_trials_cta + round_trials_factor)
        effective_trials_now = round(base_eff_trials + float(round_trials_cta) + round_trials_factor, 4)
        uniform_n_trials_dsr = max(12, int(math.ceil(max(float(base_trials + round_trials), effective_trials_now))))
        incumbent_id = str(((cur_champ or {}).get("recipe") or {}).get("id") or "")
        incumbent_same_win: dict[str, float] | None = None
        trials_this_round = 0
        for idx_c, rcp in enumerate(candidates):
            if commit_guard is not None:
                check_active()
                charge_trials(cs_trials + round_trials_factor + idx_c + 1, reserve=True)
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
                curves = out.get("curves") or []
                if (out.get("total_bars") != len(axis) or extracted_c["full_stride"] != sample_step
                        or [row.get("t") for row in curves] != expected_times
                        or extracted_c["full_returns"].size != len(expected_times) - int(sample_step > 1)):
                    candidate_times_match = False
                # 收益提取器允许诊断时用零替代坏值，正式基准比较必须核实原始输入。
                field = "hifi_ret" if sample_step == 1 else "hifi_eq"
                for row in curves:
                    value = row.get(field)
                    if type(value) not in (int, float) or not math.isfinite(value):
                        candidate_marks_valid = False
                        break
                if extracted_c["full_returns"].size >= 8:
                    candidate_return_series.append((str(rcp.get("id") or f"cand_{idx_c}"), extracted_c["full_returns"]))
                if (incumbent_id and rcp.get("id") == incumbent_id
                        and cur_champ["recipe"] == dict(rcp, high_vol_scale=rec_hv_scale, target_vol_ann=0.30,
                                                       elite_factor_formulas=eligible.get("kept", []),
                                                       elite_blend_weight=eligible.get("blend", 0.0))
                        and out.get("elite_injected_ids", []) == [f["id"] for f in eligible.get("kept", [])]
                        and all(math.isfinite(float(oos_m[k])) for k in ("sharpe", "max_drawdown_pct"))):
                    incumbent_same_win = {
                        "oos_sharpe": float(oos_m["sharpe"]),
                        "oos_max_dd_pct": float(oos_m["max_drawdown_pct"]),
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

        check_active()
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
        benchmark_errors: list[str] = []
        benchmark_returns_list = _build_panel_benchmark_returns(
            panel,
            target_len=int(full_ret_arr.size),
            stride=full_stride,
            lookback=20,
            fee_bps=5.0,
            aligned=aligned,
            pit_windows=crypto_pit_wins,
            evidence_errors=benchmark_errors,
        )
        if len(benchmark_returns_list) != 2:
            benchmark_errors.append("BENCHMARK_UNAVAILABLE")
        if not candidate_marks_valid:
            benchmark_errors.append("BENCHMARK_CANDIDATE_RETURN_UNAVAILABLE")
        if not candidate_times_match or any(len(r) != len(full_ret_arr) for r in peer_returns_list):
            benchmark_errors.append("BENCHMARK_TIMELINE_MISMATCH")
        # 即使同轮候选已凑够四列，也不能省掉缺证的基准而放行。
        if benchmark_errors:
            cpcv_pbo_res = {"ok": False, "passed": False, "reason_codes": benchmark_errors}
        else:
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
        if cs_error:
            gate_block_reasons.append("CROSS_SECTIONAL_UNVERIFIED")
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
        if cur_champ is not None and incumbent_same_win is None:
            gate_block_reasons.append("INCUMBENT_NOT_REPLAYED")
        if best_recipe not in replay_grid:
            gate_block_reasons.append("UNREPLAYABLE_RECIPE")
        purged_wf_res = {"ok": False, "passed": False, "status": "skipped", "n_folds": 0,
                         "reason_codes": ["PRECHECK_FAILED"]}
        charged_before = round_trials_cta + round_trials_factor
        replay_spent = 0.0
        if not gate_block_reasons and not synthetic_data:
            check_active()
            try:
                with account_nested_trials(charge_replay, commit_guard, reserve=reserve_replay):
                    purged_wf_res = evaluate_nested_walk_forward(
                        panel, replay_grid, db_market, interval, crypto_pit_wins,
                    )
            except RuntimeConfigConflict:
                raise
            except Exception as exc:
                if self._ledger_blocked:
                    raise
                self._record_stage_warning(stage_warnings, "nested_walk_forward", type(exc).__name__)
                purged_wf_res = {"ok": False, "passed": False, "n_folds": 0, "status": "error",
                                 "reason_codes": ["NESTED_WF_UNAVAILABLE"]}
        if not (purged_wf_res.get("ok") and purged_wf_res.get("passed") and purged_wf_res.get("n_folds") == 5):
            gate_block_reasons.extend(purged_wf_res.get("reason_codes") or ["NESTED_WF_FAILED"])
        nested_trials = max(purged_wf_res.get("trial_count", 0), replay_spent)
        if nested_trials:
            purged_wf_res["trial_count"] = nested_trials
            round_trials = int(round(charged_before + nested_trials))
            effective_trials_now = round(base_eff_trials + charged_before + nested_trials, 4)
            if nested_trials > replay_spent:
                charge_trials(charged_before + nested_trials)
            mt_gate_res = _multiple_testing(effective_trials_now)
            if not (mt_gate_res.get("ok") and mt_gate_res.get("passed")):
                gate_block_reasons.extend(mt_gate_res.get("reason_codes") or ["MULTIPLE_TESTING_FAILED"])
        scientific_gates_summary: dict[str, Any] = {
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
        if "blind" in timing_inputs:
            target, blind_panel = timing_inputs["blind"]
            scope_mode = "same_domain_out_of_pool"
            if target != db_market:
                scope_mode = "auto" if bool(self._config.get("cross_asset_hard_gate", True)) else "cross_asset_reference"
            check_active()
            try:
                # 盲池也按实际对齐后的时间轴检查，传统市场保留休市间隔。
                if target == "crypto" and not _continuous_crypto_clock(
                    _align_universe_panel(blind_panel).get("ts", ()), interval, target
                ):
                    blind_out = {"ok": False, "error": "BLIND_TIMELINE_MISMATCH"}
                else:
                    blind_out = run_cross_market_blind_validation(
                        panel,
                        blind_panel,
                        source_market=db_market,
                        target_market=target,
                        interval=interval,
                        frozen_recipe=blind_recipe,
                        validation_scope=scope_mode,
                    )
                if (blind_out.get("ok") is True
                        and blind_out.get("is_hard_gate") is (scope_mode != "cross_asset_reference")):
                    cross_market_blind = {"status": "evaluated", **blind_out}
                else:
                    cross_market_blind["status"] = "error"
                    cross_market_blind["error"] = str(blind_out.get("error") or "blind_validation_not_ok")
            except Exception as err:
                cross_market_blind["status"] = "error"
                cross_market_blind["error"] = type(err).__name__
        elif "blind" in timing:
            cross_market_blind.update(status="error", error=timing["blind"]["error"])
        if not timing_verified:
            gate_block_reasons.append("UNVERIFIED_BAR_AVAILABILITY")
        if known:
            gate_block_reasons.append("REPLAYED_INPUT")
        all_scientific_gates_passed = not gate_block_reasons
        scientific_gates_summary.update(
            all_passed=all_scientific_gates_passed,
            bar_availability=availability,
        )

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
            # 已评估的预算不可因后续审稿失败而返还。同一输入也不能自动重抽。
            if llm_dir_tested is not None:
                self._evolution["llm_experiments_tested"] += 1
                self._evolution["pending_llm_experiments"].pop(scope, None)
                self._save_evolution()
            draft = copy.deepcopy(self._evolution)
            draft["generation"] += 1
            gen_now = draft["generation"]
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
            if known:
                evo_verdict = "同一输入手动重演，仅作诊断并计入试验预算，禁止晋级"
            elif not timing_verified:
                evo_verdict = "历史行情版本或首次可得时点无法核实，仅保留诊断，禁止晋级"
                if blind_failed:
                    reason = "同域跨池" if cross_market_blind.get("validation_scope") == "same_domain_out_of_pool" else "跨市场"
                    evo_verdict += f"。{reason}空间盲测失败（仅供诊断）"
            elif blind_failed:
                promoted = False
                fps = list(draft["failed_fingerprints"])
                if cand_fp not in fps:
                    fps.append(cand_fp)
                    draft["failed_fingerprints"] = fps[-80:]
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
                    fps = list(draft["failed_fingerprints"])
                    if cand_fp not in fps:
                        fps.append(cand_fp)
                        draft["failed_fingerprints"] = fps[-80:]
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
            elif incumbent_same_win is not None:
                ref_sr = incumbent_same_win["oos_sharpe"]
                ref_dd = incumbent_same_win["oos_max_dd_pct"]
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
                    "bar_availability_verified": timing_verified,
                }
                draft["champions"][evo_key] = champ_rec
                promos = list(draft["promotions"])
                promos.append({
                    "gen": gen_now,
                    "market": primary_market,
                    "recipe_cn": best_recipe["label_cn"],
                    "promotion_tier": "BACKTEST_SURVIVOR",
                    "oos_sharpe": round(cand_sr, 2),
                    "utc": champ_rec["promoted_utc"],
                })
                draft["promotions"] = promos[-20:]
                cur_champ = champ_rec

        s6_ms = int((time.time() - s6_t0) * 1000)
        self._set_stage("cta_opt", "done", "已记录试验次数，等待审稿完成", s6_ms)

        # --------------------------------------------------------------
        # Stage 7: AI 科研审稿官总评 + 过审方案生成待人工审批研究提案
        # --------------------------------------------------------------
        s7_t0 = time.time()
        self._set_stage("llm_audit", "running", "LLM大模型科研审稿官汇总 6 步真实数据出具总评与红队审讯报告…")
        check_active()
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
        next_llm_directive = None if known else llm_report.get("next_experiment_directive")
        if (timing_verified
                and isinstance(next_llm_directive, dict) and next_llm_directive.get("id")):
            # 审稿见过主池、独立基准和盲池。只有全部证据可得后才可用于后续训练。
            draft["pending_llm_experiments"].setdefault(scope, dict(
                next_llm_directive, source_scope=scope, source_snapshot_id=data_snapshot_id,
                source_evidence=review_evidence, observed_until=review_until,
            ))

        # 试验账本先落盘。写入失败或存在并发覆盖时，禁止发出提案或同步模拟组合。
        with self._lock:
            self._evolution = draft
            self._save_evolution(commit_guard=commit_guard)
        self._set_stage(
            "cta_opt",
            "done",
            f"最优：{best_recipe['label_cn']} · 20% 盲测 {cand_ret:+.2f}% (Sharpe {cand_sr:.2f} · 死区跳过 {bridge.get('band_skipped_trades', 0)} 次 · {evo_verdict})",
            s6_ms,
        )
        self._set_stage("llm_audit", "running", "审稿结果已记录")

        # 严守铁律：仅当通过 20% 盲测门禁、四重科学硬门禁全过且 AI 审稿 PASS 时，才生成研究提案（绝不自动实盘下单）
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
                        commit_guard=commit_guard,
                        actor="agent:research_ai_dispatcher",
                        auto_approve=(self._config.get("auto_approve_research") is True
                                      and top_pos.get("side") in ("LONG", "SHORT")
                                      and isinstance(top_pos.get("symbol"), str)
                                      and db_market in ("tradfi", "crypto")),
                        venue="schwab" if db_market == "tradfi" else "binance",
                        symbol=str(top_pos["symbol"]),
                        side="BUY" if top_pos["side"] == "LONG" else "SELL",
                        notional_usd=200.0,
                        rationale=(
                            f"AI中央调度台[{run_id}] 过审方案({best_recipe['label_cn']})："
                            f"20% OOS Sharpe {cta_oos.get('sharpe', 0):.2f}, MaxDD -{cta_oos.get('max_drawdown_pct', 0):.2f}%, "
                            f"体制={reg_meta['label_cn']}。"
                        ),
                    )
                except RuntimeConfigConflict:
                    raise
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
                guard_args = {"commit_guard": commit_guard} if commit_guard is not None else {}
                if hasattr(sb, "enroll_arena_challenger"):
                    arena_enrolled = sb.enroll_arena_challenger(flat_recipe_payload, **guard_args)
                if hasattr(sb, "deploy_recipe"):
                    deploy_res = sb.deploy_recipe(flat_recipe_payload, **guard_args)
                    shadow_synced = bool(deploy_res.get("ok")) or bool((arena_enrolled or {}).get("ok"))
                else:
                    shadow_synced = bool((arena_enrolled or {}).get("ok"))
            except RuntimeConfigConflict:
                raise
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
            "diagnostic_only": known,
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
                "settlement_complete": settlement_complete,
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
            **{k: self._evolution[k] for k in ("generation", "cumulative_trials", "effective_trials")},
            "diagnostic_only": known,
            "data_snapshot_id": data_snapshot_id,
            "synthetic": synthetic_data,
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
            previous = self._latest_report, self._history
            self._latest_report = report
            self._history = [*self._history[-19:], hist_entry]
            try:
                self._save_state(commit_guard=commit_guard)
            except Exception:
                self._latest_report, self._history = previous
                raise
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
    kill_switch_path: Path | None = None,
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
                kill_switch_path=kill_switch_path,
            )
            if inst._config.get("auto_enabled"):
                inst.start_daemon()
            _DISPATCHERS[key] = inst
        elif kill_switch_path is not None and inst.kill_switch_path.resolve() != Path(kill_switch_path).resolve():
            raise RuntimeConfigConflict("科研调度急停路径不一致")
        return inst
