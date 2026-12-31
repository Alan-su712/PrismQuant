"""加密货币 7×24 纯数学 CTA × Alpha-X 微结构融合执行引擎（双核协同 · 目标波动率自适应杠杆 · 免 451）。

双核职责分工：
1. 战略大脑（Pure-Math CTA Engine）：
   - 截面动量 CSMOM × 时序动量 TSMOM × 订单流 × Ledoit-Wolf 协方差收缩 QP 求解最优多空权重 w*；
   - 基于真实组合协方差矩阵 sqrt(w^T * Sigma_ann * w) 计算 Volatility Targeting（目标年化波动率 30%）
     组合自适应总杠杆 L_CTA ∈ [0.30x, 1.80x]，叠乘 HMM 高波降杠杆与线性回撤缩仓；
   - 逐仓合约杠杆仅作为保证金效率与强平安全垫（2x~3x，强平线远离 >30%），彻底与实际风险暴露解耦。
2. 战术执行官（改造升级后的 Alpha-X 微结构引擎）：
   - 对 CTA 选中的标的执行 15m 微结构诊断（Kaufman KER 趋势效率比、布林挤压/偏离 Z-Score、量能脉冲）：
     * 顺势挤压突破共振（CTA_AX_SQUEEZE_SYNC）→ 权重增益 ×1.12、拉宽凸性止盈至 2.8R；
     * 短期过度拉伸防追高（CTA_AX_OVEREXT_GUARD）→ 权重温和缩减 ×0.72、挂单微调接针；
     * 常规趋势对齐（CTA_AX_TREND_ALIGN）→ 权重 ×1.00、标准 2.4R；
   - 全程托管给 Alpha-X ConvexityExecutionFSM：精确按 TargetNotional 建仓、服务端硬止损、1.65R 自动保本、
     半仓锁利与 ATR 移动跟踪止盈。
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from quant_system.data.market_data import fetch_market_klines
from quant_system.paths import KILL_SWITCH_PATH, crypto_alpha_state_path
from quant_system.prism_core.alpha_x.execution_fsm import (
    ConvexityExecutionFSM,
    alpha_x_state_lock,
    build_attribution_report,
    load_alpha_x_state,
)
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.venues.perps.registry import get_exchange_profile
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.cta_execution import (
    compute_correlation_cluster_weights,
    compute_extreme_vol_deleverage_scale,
    plan_cta_execution_slices,
)
from quant_system.research_os.data_warehouse import _enrich_crypto_derivatives_fields
from quant_system.runtime_config import DEFAULT_CRYPTO_UNIVERSE, load_runtime_config

CTA_FROZEN_VERSION = "alpha_x_cta_v3_frozen_202612"
CTA_HARD_LEVERAGE_CAP = 3

_DEFAULT_CTA_RECIPE: dict[str, Any] = {
    "id": "low_friction_mtf_1h_v3_derivs",
    "label_cn": "纯数学 CTA × Alpha-X v3（1h/4h/1d 多周期 · 12h 低频调仓 · Bybit/OKX 真实 Funding/OI · Maker+赢家加仓）",
    "interval": "1h",
    "w_csmom": 0.30,
    "w_tsmom": 0.35,
    "w_orderflow": 0.15,
    "w_oi_fr": 0.20,
    "w_carry": 0.15,
    "corr_cluster_threshold": 0.70,
    "top_k": 3,
    "rebalance_bars": 12,      # 每 12 根 1h 完整收盘柱（早晚各 1 次）调仓：6 个月实测把摩擦腰斩、夏普与 OOS 稳健翻倍
    "min_hold_hours": 12.0,    # 最小持仓粘性保护时长（未反手且未达止损前不因边缘排名抖动砍仓）
    "no_trade_band": 0.08,
    "mtf_trend_filter": True,  # 1h + 4h + 1d 严格因果柔和多周期趋势合成
    "high_vol_scale": 0.35,
    "allow_short": True,
    "enable_pyramiding": True, # 浮盈越过 +1.80R 保本线后允许一次 +25% 赢家安全加仓
    "target_vol_ann": 0.30,
    "min_gross_leverage": 0.30,
    "max_gross_leverage": 1.80,
}

_BARS_PER_YEAR_15M = 365.0 * 96.0
_INTERVAL_SECONDS = {
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def compute_cta_frozen_param_hash(recipe: Mapping[str, Any] | None = None) -> str:
    """计算冻结 CTA 策略配方的确定性指纹（用于 paper 证据期间防参数漂移审计）。"""
    src = dict(recipe or _DEFAULT_CTA_RECIPE)
    canonical = json.dumps(src, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _bars_per_year_for(interval: str) -> float:
    sec = _INTERVAL_SECONDS.get(str(interval or "1h").lower(), 3600)
    return float((365.0 * 86400.0) / max(60, sec))


def _http_get_json(url: str, timeout: float = 3.0) -> Any:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrismQuant-PureMathCTA-AlphaX/2.0", "Accept": "application/json"},
    )
    with open_url_live(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_binance_vision_mids(
    symbols: Sequence[str],
    *,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> dict[str, float]:
    """从全球免 451 节点批量获取最新买卖中间价。"""
    wanted = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if not wanted:
        return {}
    getter = http_get_json or _http_get_json
    encoded = urllib.parse.quote(json.dumps(wanted, separators=(",", ":")))
    for base in ("https://data-api.binance.vision", "https://api.binance.com"):
        try:
            data = getter(f"{base}/api/v3/ticker/bookTicker?symbols={encoded}", 2.8)
            if isinstance(data, list):
                out: dict[str, float] = {}
                for row in data:
                    sym = str(row.get("symbol") or "").upper()
                    bid = float(row.get("bidPrice") or 0.0)
                    ask = float(row.get("askPrice") or 0.0)
                    if sym and bid > 0.0 and ask > 0.0:
                        out[sym] = (bid + ask) / 2.0
                if out:
                    return out
        except Exception:
            continue
    return {}


def _calc_atr_pct(bars: Sequence[Mapping[str, Any]], period: int = 14) -> float:
    if len(bars) < 3:
        return 0.012
    tail = bars[-(period + 1) :]
    trs: list[float] = []
    prev_c = float(tail[0].get("c") or tail[0].get("close") or 0.0)
    for b in tail[1:]:
        h = float(b.get("h") or b.get("high") or prev_c)
        l = float(b.get("l") or b.get("low") or prev_c)
        c = float(b.get("c") or b.get("close") or prev_c)
        if prev_c > 0:
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c)) / prev_c
            trs.append(tr)
        prev_c = c
    if not trs:
        return 0.012
    val = sum(trs) / len(trs)
    return max(0.004, min(0.08, float(val)))


def _fetch_one_vision_klines(
    sym: str,
    interval: str,
    limit: int,
    *,
    enrich_derivatives: bool = True,
) -> list[dict[str, Any]]:
    """直连免 451 的 data-api.binance.vision 拉取单币 K 线，并叠加 Bybit/OKX 真实 Funding/OI 正交衍生品字段。"""
    su = str(sym).strip().upper()
    if not su:
        return []
    url = (
        "https://data-api.binance.vision/api/v3/klines"
        f"?symbol={urllib.parse.quote(su)}&interval={urllib.parse.quote(interval)}&limit={int(limit)}"
    )
    clean: list[dict[str, Any]] = []
    try:
        rows = _http_get_json(url, timeout=3.0)
        if isinstance(rows, list) and rows:
            for r in rows:
                if not isinstance(r, (list, tuple)) or len(r) < 6:
                    continue
                t = int(r[0]) // 1000
                o, h, l, cl, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
                qv = float(r[7]) if len(r) > 7 else (v * cl)
                n_tr = int(r[8]) if len(r) > 8 else 0
                tbv = float(r[9]) if len(r) > 9 else 0.0
                tbqv = float(r[10]) if len(r) > 10 else 0.0
                if t > 0 and cl > 0:
                    clean.append(
                        {
                            "t": t,
                            "o": o,
                            "h": h,
                            "l": l,
                            "c": cl,
                            "v": v,
                            "qv": qv,
                            "n": n_tr,
                            "tbv": tbv,
                            "tbqv": tbqv,
                        }
                    )
    except Exception:
        clean = []
    if len(clean) < 40:
        try:
            res = fetch_market_klines(market="crypto", symbol=su, interval=interval, limit=limit)
            raw = list(res.get("candles") or [])
            clean = []
            for c in raw:
                t = int(c.get("t") or c.get("time") or 0)
                o = float(c.get("o") or c.get("open") or 0.0)
                h = float(c.get("h") or c.get("high") or o)
                l = float(c.get("l") or c.get("low") or o)
                cl = float(c.get("c") or c.get("close") or o)
                v = float(c.get("v") or c.get("volume") or 0.0)
                if t > 0 and cl > 0:
                    clean.append({"t": t, "o": o, "h": h, "l": l, "c": cl, "v": v})
        except Exception:
            clean = []
    if len(clean) >= 40 and enrich_derivatives:
        try:
            clean = _enrich_crypto_derivatives_fields(su, interval, clean, prefer_fapi=False)
        except Exception:
            pass
    return clean if len(clean) >= 40 else []


_DERIVS_CACHE_LOCK = threading.Lock()
_DERIVS_ENRICH_CACHE: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
_DERIVS_CACHE_MAX_ENTRIES = 64


def resolve_cta_fsm_params(rt_cfg: Any) -> dict[str, float]:
    """从运行期配置读取并安全夹紧纯数学 CTA 与 1s WS 共享的 FSM 风控参数。"""
    def _clamp(raw: Any, default: float, lo: float, hi: float) -> float:
        try:
            val = float(raw)
            if not math.isfinite(val):
                return default
            return round(min(hi, max(lo, val)), 2)
        except (TypeError, ValueError):
            return default

    return {
        "breakeven_r": _clamp(getattr(rt_cfg, "crypto_breakeven_r", None), 1.25, 0.8, 3.0),
        "trailing_atr_mult": _clamp(getattr(rt_cfg, "crypto_trailing_atr_mult", None), 1.8, 0.8, 4.0),
        "max_dd_stop_pct": _clamp(getattr(rt_cfg, "crypto_live_max_dd_stop_pct", None), 20.0, 5.0, 50.0),
    }


def _fetch_crypto_cta_panel(
    symbols: Sequence[str],
    *,
    interval: str = "1h",
    limit: int = 240,
    enrich_derivatives: bool = True,
    kline_timeout_s: float = 8.0,
    derivs_timeout_s: float = 5.0,
) -> dict[str, list[dict[str, Any]]]:
    """两阶段解耦拉取多币种 K 线与衍生品字段：

    阶段 1：并发直连免 451 节点拉完 K 线（独立超时，先保住 panel，绝不因衍生品慢而被整条丢弃）；
    阶段 2：仅当 enrich_derivatives=True 时，以短总预算并发做 Bybit/OKX 衍生品 enrich（按
            (sym, interval, last_bar_ts) 缓存），超时立即非阻塞放弃并优雅降级保留 K 线。
    """
    syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    panel: dict[str, list[dict[str, Any]]] = {}
    if not syms:
        return panel

    # 阶段 1：纯 K 线并发拉取（禁用内联衍生品请求）
    k_pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(syms))))
    k_futs = {
        k_pool.submit(_fetch_one_vision_klines, sym, interval, limit, enrich_derivatives=False): sym
        for sym in syms
    }
    try:
        done, _ = futures_wait(k_futs.keys(), timeout=max(0.5, float(kline_timeout_s)))
        for fut in done:
            sym = k_futs[fut]
            try:
                rows = fut.result(timeout=0.0)
                if len(rows) >= 40:
                    panel[sym] = rows
            except Exception:
                continue
    finally:
        k_pool.shutdown(wait=False, cancel_futures=True)

    if not panel or not enrich_derivatives:
        return panel

    # 阶段 2：缓存优先 + 短预算并发衍生品 enrich（超时优雅降级保留 K 线，绝不 wait=True 阻塞）
    to_enrich: list[tuple[str, int, list[dict[str, Any]]]] = []
    for sym, bars in list(panel.items()):
        last_ts = int(bars[-1].get("t") or 0) if bars else 0
        cache_key = (sym, interval, last_ts)
        cached: list[dict[str, Any]] | None = None
        if last_ts > 0:
            with _DERIVS_CACHE_LOCK:
                hit = _DERIVS_ENRICH_CACHE.get(cache_key)
                if hit is not None and len(hit) == len(bars):
                    cached = [dict(b) for b in hit]
        if cached is not None:
            panel[sym] = cached
        else:
            to_enrich.append((sym, last_ts, [dict(b) for b in bars]))

    if not to_enrich:
        return panel

    d_pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(to_enrich))))
    d_futs = {
        d_pool.submit(_enrich_crypto_derivatives_fields, sym, interval, bars_copy, prefer_fapi=False): (sym, last_ts)
        for sym, last_ts, bars_copy in to_enrich
    }
    try:
        done_d, _ = futures_wait(d_futs.keys(), timeout=max(0.2, float(derivs_timeout_s)))
        for fut in done_d:
            sym, last_ts = d_futs[fut]
            try:
                enriched = fut.result(timeout=0.0)
                if isinstance(enriched, list) and len(enriched) >= 40:
                    panel[sym] = enriched
                    if last_ts > 0:
                        with _DERIVS_CACHE_LOCK:
                            if len(_DERIVS_ENRICH_CACHE) >= _DERIVS_CACHE_MAX_ENTRIES:
                                _DERIVS_ENRICH_CACHE.pop(next(iter(_DERIVS_ENRICH_CACHE)))
                            _DERIVS_ENRICH_CACHE[(sym, interval, last_ts)] = [dict(b) for b in enriched]
            except Exception:
                continue
    finally:
        d_pool.shutdown(wait=False, cancel_futures=True)

    return panel


def compute_cta_vol_target_leverage(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    signed_weights: Mapping[str, float],
    *,
    target_vol_ann: float = 0.30,
    min_leverage: float = 0.30,
    max_leverage: float = 1.80,
    current_drawdown_pct: float = 0.0,
    shrinkage: float = 0.30,
    bars_per_year: float = _BARS_PER_YEAR_15M,
) -> dict[str, Any]:
    """基于 Ledoit-Wolf 收缩协方差矩阵的组合目标波动率（Volatility Targeting）自适应总杠杆求解器。

    公式：
      1) sigma_p = sqrt(w^T * Sigma_shrunk * w * bars_per_year)
      2) L_raw   = clip(target_vol_ann / max(sigma_p, 0.12), min_leverage, max_leverage)
      3) HMM/极端高波检测：若近 24 根组合短波 > 近 160 根基线波动的 1.65 倍，触发高波缩放 m_hmm = 0.55
      4) 线性回撤保护：回撤 > 6% 起平滑降档至最低 0.45x
      5) L_CTA = clip(L_raw * m_hmm * m_dd, min_leverage, max_leverage)
    """
    active = [(s, float(w)) for s, w in signed_weights.items() if abs(float(w)) > 1e-6 and s in panel]
    if not active:
        return {
            "gross_leverage": round(min_leverage, 3),
            "portfolio_vol_ann_pct": 0.0,
            "target_vol_ann_pct": round(target_vol_ann * 100.0, 1),
            "hmm_high_vol": False,
            "hmm_scale": 1.0,
            "dd_scale": 1.0,
        }

    # 归一化输入权重以便衡量单位总敞口（1.0x）的组合真实年化波动率
    gross_in = sum(abs(w) for _, w in active)
    w_vec = np.array([w / max(gross_in, 1e-9) for _, w in active], dtype=np.float64)

    ret_cols: list[np.ndarray] = []
    min_len = 999999
    for sym, _ in active:
        closes = np.array([float(b.get("c") or b.get("close") or 0.0) for b in panel[sym]], dtype=np.float64)
        closes = closes[closes > 0.0]
        if closes.size < 20:
            continue
        rets = np.diff(np.log(closes))
        ret_cols.append(rets)
        min_len = min(min_len, rets.size)

    if len(ret_cols) != len(active) or min_len < 16:
        return {
            "gross_leverage": 1.0,
            "portfolio_vol_ann_pct": round(target_vol_ann * 100.0, 1),
            "target_vol_ann_pct": round(target_vol_ann * 100.0, 1),
            "hmm_high_vol": False,
            "hmm_scale": 1.0,
            "dd_scale": 1.0,
        }

    win = min(min_len, 160)
    mat = np.column_stack([r[-win:] for r in ret_cols])
    cov_raw = np.cov(mat, rowvar=False)
    if cov_raw.ndim == 0:
        cov_raw = np.array([[float(cov_raw)]], dtype=np.float64)
    diag = np.diag(np.maximum(np.diag(cov_raw), 1e-10))
    cov_shrunk = (1.0 - shrinkage) * cov_raw + shrinkage * diag

    port_var_bar = max(1e-12, float(w_vec @ cov_shrunk @ w_vec))
    sigma_p_ann = math.sqrt(port_var_bar * bars_per_year)

    # HMM / 短长波动率比极端高波检测（近 24 根 6 小时 vs 全窗口 40 小时基线）
    port_rets = mat @ w_vec
    short_vol = float(np.std(port_rets[-24:])) if port_rets.size >= 24 else float(np.std(port_rets))
    base_vol = max(1e-8, float(np.std(port_rets)))
    vol_ratio = short_vol / base_vol
    hmm_high_vol = vol_ratio >= 1.65 or sigma_p_ann >= 0.95
    hmm_scale = 0.55 if hmm_high_vol else (0.80 if vol_ratio >= 1.35 else 1.0)

    # 相关性聚类有效独立押注数与相关性坍缩危机动态减仓
    c_diag = compute_correlation_cluster_weights(mat, w_vec, corr_threshold=0.70, max_cluster_gross=0.75)
    tail_res = compute_extreme_vol_deleverage_scale(
        sigma_p_ann,
        float(target_vol_ann),
        short_long_vol_ratio=vol_ratio,
        mean_abs_corr=float(c_diag.get("mean_abs_corr", 0.0)),
    )

    # 线性回撤平滑缩仓（6% 开始降档，16% 降至 0.45x）
    dd = max(0.0, float(current_drawdown_pct or 0.0))
    if dd <= 6.0:
        dd_scale = 1.0
    elif dd >= 16.0:
        dd_scale = 0.45
    else:
        dd_scale = 1.0 - ((dd - 6.0) / 10.0) * 0.55

    l_raw = float(target_vol_ann) / max(sigma_p_ann, 0.12)
    defense_mult = hmm_scale * dd_scale * float(tail_res["tail_scale"])
    l_clamped = min(float(max_leverage), l_raw)
    if defense_mult < 0.9999:
        # 高波/相关性危机/回撤防卫降杠激活时，禁止 min_leverage 地板反向架空降杠
        l_eff = max(0.05, min(float(max_leverage), l_clamped * defense_mult))
    else:
        l_eff = max(float(min_leverage), l_clamped)

    return {
        "gross_leverage": round(l_eff, 3),
        "portfolio_vol_ann_pct": round(sigma_p_ann * 100.0, 2),
        "target_vol_ann_pct": round(target_vol_ann * 100.0, 1),
        "vol_ratio_short_long": round(vol_ratio, 2),
        "hmm_high_vol": bool(hmm_high_vol),
        "hmm_scale": round(hmm_scale, 2),
        "dd_scale": round(dd_scale, 2),
        "effective_n_bets": float(c_diag.get("effective_n_bets", 0.0)),
        "mean_abs_corr": float(c_diag.get("mean_abs_corr", 0.0)),
        "tail_scale": float(tail_res["tail_scale"]),
        "corr_crisis_triggered": bool(tail_res["corr_crisis_triggered"]),
    }


def evaluate_alpha_x_microstructure_overlay(
    bars: Sequence[Mapping[str, Any]],
    side: str,
) -> dict[str, Any]:
    """改造后的 Alpha-X 微结构战术执行官：

    不再与纯数学 CTA 争抢方向，而是基于 15m 微结构特征（Kaufman 趋势效率比 KER、布林挤压与偏离 Z、量能脉冲）
    输出战术仓位微调系数（0.72~1.12）、挂单接针偏移、凸性盈亏比与微结构体制标签。
    """
    closes = np.array([float(b.get("c") or b.get("close") or 0.0) for b in bars], dtype=np.float64)
    vols = np.array([float(b.get("v") or b.get("volume") or 0.0) for b in bars], dtype=np.float64)
    closes = closes[closes > 0.0]
    if closes.size < 24:
        return {
            "regime": "CTA_AX_TREND_ALIGN",
            "allow_open": True,
            "weight_mult": 1.0,
            "expected_rr": 2.4,
            "maker_offset_bps": 2.0,
            "ker_15m": 0.35,
            "bb_z": 0.0,
            "note": "样本热身态 · 标准执行",
        }

    # 1) Kaufman 趋势效率比 (KER-16)
    win_k = closes[-17:]
    net_move = abs(float(win_k[-1] - win_k[0]))
    path_sum = float(np.sum(np.abs(np.diff(win_k))))
    ker = net_move / max(path_sum, 1e-12)

    # 2) 布林偏离 Z-Score & 带宽挤压
    win_b = closes[-20:]
    mu = float(np.mean(win_b))
    sd = max(1e-9, float(np.std(win_b)))
    bb_z = (float(win_b[-1]) - mu) / sd
    signed_z = bb_z if side == "LONG" else -bb_z

    # 3) 量能脉冲 Z
    vol_ratio = float(vols[-1] / max(float(np.mean(vols[-20:])), 1e-9)) if vols.size >= 20 else 1.0

    # 战术微结构协同裁决
    if ker < 0.24:
        # 锯齿震荡市硬门禁：实盘归因显示震荡市胜率仅 35.5%，直接拒开新仓留现金，避免反复磨损
        return {
            "regime": "CTA_AX_CHOP_DAMP",
            "allow_open": False,
            "weight_mult": 0.0,
            "expected_rr": 2.1,
            "maker_offset_bps": 4.0,
            "ker_15m": round(ker, 3),
            "bb_z": round(bb_z, 2),
            "note": f"Alpha-X锯齿拒开仓(KER={ker:.2f}<0.24·空仓观望降摩擦)",
        }
    if signed_z >= 2.15:
        # 顺势方向短期已严重拉伸，Alpha-X 防追高护盾介入：温和缩仓 + 挂更深 Maker 限价接针
        return {
            "regime": "CTA_AX_OVEREXT_GUARD",
            "allow_open": True,
            "weight_mult": 0.72,
            "expected_rr": 2.2,
            "maker_offset_bps": 6.0,
            "ker_15m": round(ker, 3),
            "bb_z": round(bb_z, 2),
            "note": f"Alpha-X防追高护盾(Z={bb_z:+.2f}·缩权0.72x·回撤接针)",
        }
    if ker >= 0.42 and 0.35 <= signed_z <= 1.85 and vol_ratio >= 0.85:
        # 顺势高效率趋势 / 挤压突破共振：Alpha-X 凸性增益 ×1.12 + 放宽止盈至 2.8R
        return {
            "regime": "CTA_AX_SQUEEZE_SYNC",
            "allow_open": True,
            "weight_mult": 1.12,
            "expected_rr": 2.8,
            "maker_offset_bps": 1.5,
            "ker_15m": round(ker, 3),
            "bb_z": round(bb_z, 2),
            "note": f"Alpha-X趋势共振(KER={ker:.2f}·增益1.12x·2.8R凸性)",
        }
    return {
        "regime": "CTA_AX_TREND_ALIGN",
        "allow_open": True,
        "weight_mult": 1.0,
        "expected_rr": 2.6,
        "maker_offset_bps": 2.0,
        "ker_15m": round(ker, 3),
        "bb_z": round(bb_z, 2),
        "note": f"Alpha-X稳态对齐(KER={ker:.2f}·Z={bb_z:+.2f})",
    }


def run_crypto_pure_math_cta_cycle(
    *,
    venue_id: str | None = None,
    symbols: Sequence[str] | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    leverage_override: int | None = None,
    runtime_config_path: Path | None = None,
    kill_switch_path: Path | None = None,
    state_path: Path | None = None,
    attribution_path: Path | None = None,
    panel_override: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    marks_override: Mapping[str, float] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一轮完整的「纯数学 CTA × Alpha-X 双核融合」7×24 加密主模拟盘闭环。"""
    from quant_system.runtime_config import is_crypto_venue

    rt_cfg = load_runtime_config(runtime_config_path)
    vid = str(venue_id or (rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance")).strip().lower()
    if not is_crypto_venue(vid):
        vid = "binance"
    prof = str(risk_profile or rt_cfg.crypto_risk_profile or "standard").strip().lower()
    cap = float(capital_usd if capital_usd is not None else rt_cfg.crypto_paper_capital_usd)
    ref_now = now or datetime.now(timezone.utc)
    now_iso = ref_now.isoformat()
    eff_kill_path = Path(kill_switch_path or KILL_SWITCH_PATH)
    kill_active = eff_kill_path.exists()

    ex_prof = get_exchange_profile(vid)
    recipe = dict(_DEFAULT_CTA_RECIPE)
    interval = str(recipe.get("interval") or "1h")
    eff_state_path = Path(state_path or crypto_alpha_state_path(vid))
    fsm_params = resolve_cta_fsm_params(rt_cfg)

    # 先在锁外只读预检状态以决定需要拉取的币种与衍生品历史，避免拿锁等待外部网络请求
    pre_state = load_alpha_x_state(
        vid,
        state_path=eff_state_path,
        initial_capital_usd=cap,
        risk_profile=prof,
    )
    cfg_uni = tuple(getattr(rt_cfg, "crypto_universe", ()) or DEFAULT_CRYPTO_UNIVERSE)
    held_syms = [str(s).upper() for s in (pre_state.get("positions") or {}).keys()]
    raw_syms = list(symbols) if symbols else list(cfg_uni)
    target_syms = list(dict.fromkeys([*(str(s).upper() for s in raw_syms if str(s).strip()), *held_syms]))[:12]

    pre_meta = pre_state.get("cta_meta") if isinstance(pre_state.get("cta_meta"), dict) else {}
    pre_last_rebal_ts = int(pre_meta.get("last_rebalance_bar_ts") or 0)
    bar_sec = _INTERVAL_SECONDS.get(interval.lower(), 3600)
    rebal_cooldown_sec = max(1, int(recipe["rebalance_bars"])) * bar_sec
    pre_has_open = bool(pre_state.get("positions"))
    # 预判本轮是否接近/进入调仓窗口：非调仓窗口的 30s 盯市心跳跳过 Bybit/OKX 历史分页，既省带宽又防触发公共限流
    est_closed_ts = (int(ref_now.timestamp()) // bar_sec - 1) * bar_sec
    need_derivs_history = (not pre_has_open) or (pre_last_rebal_ts == 0) or (est_closed_ts - pre_last_rebal_ts >= rebal_cooldown_sec)

    if panel_override is not None:
        panel: dict[str, list[dict[str, Any]]] = {
            str(k).upper(): [dict(x) for x in v] for k, v in panel_override.items() if v
        }
    else:
        raw_panel = _fetch_crypto_cta_panel(
            target_syms,
            interval=interval,
            limit=241,
            enrich_derivatives=need_derivs_history,
        )
        # 严格剥离最后一根尚未收盘的跳动 K 线，避免盘中噪音触发高频伪轮动
        panel = {sym: (bars[:-1] if len(bars) > 60 else bars) for sym, bars in raw_panel.items()}

    if len(panel) < 2:
        raise RuntimeError(f"纯数学 CTA 加密行情面板不足（可用 {len(panel)} 标的，至少需 2 标的）")

    # 汇总最新实时中间价（优先免 451 盘口，兜底 K 线最后一根收盘）与实时永续资金费率（%）
    marks: dict[str, float] = {}
    if marks_override is not None:
        marks = {str(k).upper(): float(v) for k, v in marks_override.items() if float(v) > 0}
    else:
        marks = _fetch_binance_vision_mids(list(panel.keys()))
    atr_pcts: dict[str, float] = {}
    fresh_funding_rates_pct: dict[str, float] = {}
    fresh_funding_intervals_sec: dict[str, int] = {}
    fresh_deriv_sources: set[str] = set()
    latest_closed_ts = 0
    for sym, bars in panel.items():
        if sym not in marks and bars:
            marks[sym] = float(bars[-1]["c"])
        atr_pcts[sym] = _calc_atr_pct(bars)
        if bars:
            last_bar = bars[-1]
            latest_closed_ts = max(latest_closed_ts, int(last_bar.get("t") or 0))
            fr_val = float(last_bar.get("funding_rate") or 0.0)
            if abs(fr_val) > 1e-9:
                fresh_funding_rates_pct[sym] = round(fr_val * 100.0, 5)
            raw_iv = int(last_bar.get("funding_interval_sec") or 0)
            if raw_iv in {3600, 7200, 14400, 28800}:
                fresh_funding_intervals_sec[sym] = raw_iv
            ds = str(last_bar.get("derivs_source") or "").strip()
            if ds and ds != "none":
                fresh_deriv_sources.add(ds)

    frozen_param_hash = compute_cta_frozen_param_hash(recipe)
    atr_pcts_100 = {k: round(v * 100.0, 4) for k, v in atr_pcts.items()}

    # 外部行情拉取完毕后，再拿跨进程状态锁加载磁盘最新状态 → 演进 → 调仓 → 原子落盘
    with alpha_x_state_lock(eff_state_path):
        fsm = ConvexityExecutionFSM(
            vid,
            state_path=eff_state_path,
            attribution_path=attribution_path,
            initial_capital_usd=cap,
            risk_profile=prof,
            maker_only_entry=True,
            breakeven_r=fsm_params["breakeven_r"],
            trailing_atr_mult=fsm_params["trailing_atr_mult"],
            max_dd_stop_pct=fsm_params["max_dd_stop_pct"],
            half_risk_r=None,
            stale_crypto_hours=0.0,
            enable_pyramiding=bool(recipe.get("enable_pyramiding", True)),
            pyramid_trigger_r=1.80,
            pyramid_add_ratio=0.25,
        )
        prev_meta = fsm.state.get("cta_meta") if isinstance(fsm.state.get("cta_meta"), dict) else {}
        last_rebal_ts = int(prev_meta.get("last_rebalance_bar_ts") or 0)
        live_funding_rates_pct: dict[str, float] = dict(prev_meta.get("live_funding_rates_pct") or {})
        live_funding_rates_pct.update(fresh_funding_rates_pct)
        live_funding_intervals_sec: dict[str, int] = {
            str(k): int(v) for k, v in (prev_meta.get("live_funding_intervals_sec") or {}).items()
            if int(v or 0) in {3600, 7200, 14400, 28800}
        }
        live_funding_intervals_sec.update(fresh_funding_intervals_sec)
        deriv_sources_seen: set[str] = (set(prev_meta.get("derivs_sources") or []) - {"none"}) | fresh_deriv_sources

        # 1) Alpha-X FSM 持仓实时盯市与按实际结算周期(1h/4h/8h)真实资金费结算 / 服务端止损 / 保本 / 1.80R 赢家安全加仓 / ATR 移动止盈巡检
        step_events = fsm.update_positions(
            marks,
            atr_pcts_100,
            funding_rates_pct=live_funding_rates_pct or None,
            funding_intervals_sec=live_funding_intervals_sec or None,
            now=ref_now,
        )
        equity_now = max(100.0, float(fsm.state.get("equity_usd") or cap))
        cur_dd_pct = float(fsm.state.get("current_drawdown_pct") or 0.0)

        # 调仓节流锁：只有首次空仓启动，或距离上次调仓已走完 >= rebalance_bars 根完整收盘 K 线时，才允许执行 CTA 轮动
        has_open_positions = bool(fsm.state.get("positions"))
        rebalance_due = (not has_open_positions and last_rebal_ts == 0) or (
            latest_closed_ts <= 0
        ) or (latest_closed_ts - last_rebal_ts >= rebal_cooldown_sec)

        # 非调仓窗口且有在途持仓（或刚完成一轮）：直接跳过重算与轮动，仅保留盯市/硬止损/移动止盈守护，彻底消灭高频手续费磨损
        if not rebalance_due and has_open_positions:
            fsm.state["engine"] = "pure_math_cta_alphax_v2"
            fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
            fsm.state["execution_mode"] = "paper"
            fsm.state["kill_switch"] = kill_active
            fsm.state["trade_scope"] = "crypto_major"
            fsm.state["leverage_mode"] = "cta_vol_target"
            fsm.state["last_atr_pcts"] = {k: round(v * 100.0, 3) for k, v in atr_pcts.items()}
            next_in_min = max(0.0, (rebal_cooldown_sec - (latest_closed_ts - last_rebal_ts)) / 60.0)
            cur_meta = dict(prev_meta)
            cur_meta["recipe_id"] = recipe["id"]
            cur_meta["frozen_strategy_version"] = CTA_FROZEN_VERSION
            cur_meta["frozen_param_hash"] = frozen_param_hash
            cur_meta["cta_hard_leverage_cap"] = CTA_HARD_LEVERAGE_CAP
            cur_meta["rebalance_bars"] = int(recipe["rebalance_bars"])
            cur_meta["live_funding_rates_pct"] = live_funding_rates_pct
            cur_meta["live_funding_intervals_sec"] = live_funding_intervals_sec
            cur_meta["updated_utc"] = now_iso
            cur_meta["rebalance_skipped_cooldown"] = True
            cur_meta["next_rebalance_in_min"] = round(next_in_min, 1)
            fsm.state["cta_meta"] = cur_meta
            fsm.save()
            report = build_attribution_report(fsm.state)
            return {
                "ok": True,
                "venue": vid,
                "strategy_mode": "pure_math_cta",
                "execution_mode": "paper",
                "rebalanced": False,
                "exchange_profile": ex_prof.to_dict(),
                "state": fsm.state,
                "attribution": report,
                "step_events": step_events,
                "opened": [],
                "live_executions": [],
                "live_errors": [],
            }

        # 2) 纯数学 CTA 战略大脑计算多空最优权重 w*
        cta_res = run_pure_math_cta_pipeline(
            panel,
            market="crypto",
            interval=interval,
            top_k=int(recipe["top_k"]),
            allow_short=bool(recipe["allow_short"]),
            w_csmom=float(recipe["w_csmom"]),
            w_tsmom=float(recipe["w_tsmom"]),
            w_orderflow=float(recipe["w_orderflow"]),
            w_oi_fr=float(recipe["w_oi_fr"]),
            w_carry=float(recipe.get("w_carry", 0.15)),
            corr_cluster_threshold=float(recipe.get("corr_cluster_threshold", 0.70)),
            rebalance_bars=int(recipe["rebalance_bars"]),
            no_trade_band=float(recipe["no_trade_band"]),
            mtf_trend_filter=bool(recipe["mtf_trend_filter"]),
            high_vol_scale=float(recipe["high_vol_scale"]),
            enable_pyramiding=bool(recipe.get("enable_pyramiding", True)),
        )
        if not cta_res.get("ok"):
            raise RuntimeError(str(cta_res.get("error") or "纯数学 CTA 权重求解失败"))

        # 3) 融合 Alpha-X 战术微结构评估 + PrismChronos 超临界强平雪崩反挡车拦截 + 目标波动率自适应杠杆
        from quant_system.strategy.lab_risk_overlay import (
            evaluate_chronos_cascade_guard,
            evaluate_rmt_regime_valve,
        )

        raw_desired: dict[str, dict[str, Any]] = {}
        signed_weights_for_vol: dict[str, float] = {}
        chop_filtered: list[str] = []
        chronos_blocked: list[dict[str, Any]] = []
        alloc_rows = cta_res.get("latest_live_allocation") or cta_res.get("latest_sim_allocation") or []
        for item in alloc_rows:
            sym = str(item.get("symbol") or "").upper()
            side = str(item.get("side") or "").upper()
            wt_pct = abs(float(item.get("weight_pct") or 0.0))
            if sym in marks and side in {"LONG", "SHORT"} and wt_pct >= 3.0:
                ax_ov = evaluate_alpha_x_microstructure_overlay(panel[sym], side)
                if not ax_ov.get("allow_open", True):
                    chop_filtered.append(sym)
                    continue
                # PrismChronos 强平级联势能场反挡车保护：超临界雪崩踩踏态严禁逆势开新仓接飞刀
                sym_fr_pct = float(live_funding_rates_pct.get(sym) or 0.01)
                last_bar_sym = panel[sym][-1] if panel.get(sym) else {}
                sym_oi_usd = float(last_bar_sym.get("oi_usd") or 0.0)
                if sym_oi_usd <= 0.0:
                    sym_oi_base = float(last_bar_sym.get("oi") or 0.0)
                    mark_px_oi = float(marks.get(sym) or last_bar_sym.get("c") or 0.0)
                    sym_oi_usd = sym_oi_base * mark_px_oi if (sym_oi_base > 0.0 and mark_px_oi > 0.0) else 0.0
                chr_chk = evaluate_chronos_cascade_guard(
                    sym,
                    panel[sym],
                    side,
                    funding_8h_pct=sym_fr_pct,
                    open_interest_usd=sym_oi_usd,
                )
                if not chr_chk.get("allow_open", True):
                    chronos_blocked.append({
                        "symbol": sym,
                        "side": side,
                        "phase_regime": chr_chk.get("phase_regime"),
                        "criticality": chr_chk.get("dominant_criticality"),
                    })
                    continue
                adj_wt = (wt_pct / 100.0) * float(ax_ov["weight_mult"])
                raw_desired[sym] = {
                    "side": side,
                    "cta_weight_pct": wt_pct,
                    "adj_weight_raw": adj_wt,
                    "alpha_x": ax_ov,
                }
                signed_weights_for_vol[sym] = adj_wt if side == "LONG" else -adj_wt

        # 仅当总权重 > 1.0 时压缩归一化至 1.0；当降杠将 tot_adj 压低至 < 1.0 时严禁强行归一化拉回 1.0 抹平降杠
        tot_adj = sum(v["adj_weight_raw"] for v in raw_desired.values())
        exposure_scale = min(1.0, tot_adj) if tot_adj > 1e-9 else 0.0
        if tot_adj > 1.0:
            for info in raw_desired.values():
                info["norm_weight"] = info["adj_weight_raw"] / tot_adj
        elif tot_adj > 1e-9:
            for info in raw_desired.values():
                info["norm_weight"] = info["adj_weight_raw"]
        else:
            for info in raw_desired.values():
                info["norm_weight"] = 0.0

        live_cluster_summary: dict[str, Any] = {"effective_n_bets": float(len(raw_desired)), "crowding_haircut_pct": 0.0}
        if len(raw_desired) >= 2:
            sel_syms = list(raw_desired.keys())
            ret_lists: list[np.ndarray] = []
            min_r_len = 999999
            for s_k in sel_syms:
                c_arr = np.array([float(b.get("c") or 0.0) for b in panel[s_k]], dtype=np.float64)
                c_arr = c_arr[c_arr > 0.0]
                if c_arr.size >= 16:
                    r_arr = np.diff(np.log(c_arr))
                    ret_lists.append(r_arr)
                    min_r_len = min(min_r_len, r_arr.size)
            if len(ret_lists) == len(sel_syms) and min_r_len >= 12:
                w_l_vec = np.array(
                    [raw_desired[s_k]["norm_weight"] * (1.0 if raw_desired[s_k]["side"] == "LONG" else -1.0) for s_k in sel_syms],
                    dtype=np.float64,
                )
                r_mat = np.column_stack([r[-min(min_r_len, 120):] for r in ret_lists])
                c_adj = compute_correlation_cluster_weights(
                    r_mat,
                    w_l_vec,
                    corr_threshold=float(recipe.get("corr_cluster_threshold", 0.70)),
                    max_cluster_gross=0.72,
                )
                adj_w_vec = np.asarray(c_adj["weights"], dtype=np.float64)
                for i_s, s_k in enumerate(sel_syms):
                    raw_desired[s_k]["norm_weight"] = abs(float(adj_w_vec[i_s]))
                    signed_weights_for_vol[s_k] = float(adj_w_vec[i_s])
                live_cluster_summary = {
                    "effective_n_bets": float(c_adj.get("effective_n_bets", 0.0)),
                    "mean_abs_corr": float(c_adj.get("mean_abs_corr", 0.0)),
                    "crowding_haircut_pct": float(c_adj.get("crowding_haircut_pct", 0.0)),
                    "cluster_count": int(c_adj.get("cluster_count", 0)),
                }

        vol_lev_info = compute_cta_vol_target_leverage(
            panel,
            signed_weights_for_vol,
            target_vol_ann=float(recipe["target_vol_ann"]),
            min_leverage=float(recipe["min_gross_leverage"]),
            max_leverage=float(recipe["max_gross_leverage"]),
            current_drawdown_pct=cur_dd_pct,
            bars_per_year=_bars_per_year_for(interval),
        )
        # 叠加 RMT 随机矩阵去噪 × SPD Fisher-Rao 测地距离体制漂移降杠杆阀（禁止 min_gross_leverage 地板覆盖防卫降杠）
        rmt_overlay = evaluate_rmt_regime_valve(panel, recent_window=20, baseline_window=60)
        rmt_mult = float(rmt_overlay.get("de_risk_multiplier") or 1.0)
        base_gross_lev = round(float(vol_lev_info["gross_leverage"]) * rmt_mult, 4)
        if leverage_override is not None and leverage_override > 0:
            base_gross_lev = min(float(recipe["max_gross_leverage"]), max(0.30, float(leverage_override) * 0.5))
        final_gross_weight = sum(float(v["norm_weight"]) for v in raw_desired.values())
        gross_lev = round(base_gross_lev * final_gross_weight, 4)

        # 4) 按纯数学 CTA × Alpha-X 精确目标名义仓位执行调仓（含持仓粘性滞回，防止边缘排名抖动频繁砍仓）
        opened: list[dict[str, Any]] = []
        signals_out: list[dict[str, Any]] = []
        min_hold_sec = float(recipe.get("min_hold_hours", 4.0)) * 3600.0

        if not kill_active and not bool(fsm.state.get("dd_circuit_latched")):
            cur_positions = dict(fsm.state.get("positions") or {})
            for sym, pos in cur_positions.items():
                tgt = raw_desired.get(sym)
                cur_side = str(pos.get("side") or "").upper()
                mark_px = float(marks.get(sym) or pos.get("mark_price") or 0.0)
                if mark_px <= 0.0:
                    continue
                # 方向彻底反转 -> 立即轮动平仓；若仅掉出 Top-K 但未满最小持仓时长 -> 保留仓位让利润奔跑（由硬止损/移动止盈守护）
                side_flipped = tgt is not None and tgt["side"] != cur_side
                opened_utc_str = str(pos.get("opened_utc") or pos.get("opened_at") or "")
                held_sec = min_hold_sec + 1.0
                if opened_utc_str:
                    try:
                        dt_open = datetime.fromisoformat(opened_utc_str.replace("Z", "+00:00"))
                        held_sec = max(0.0, (ref_now - dt_open).total_seconds())
                    except ValueError:
                        held_sec = min_hold_sec + 1.0
                should_rotate = side_flipped or (tgt is None and held_sec >= min_hold_sec)
                if should_rotate:
                    closed_ev = fsm._close_full(
                        sym,
                        exit_price=mark_px,
                        reason="PURE_MATH_CTA_ROTATE",
                        liquidated=False,
                        ts=now_iso,
                    )
                    step_events.append(
                        {
                            "event": "CTA_ROTATE_CLOSE",
                            "symbol": sym,
                            "side": cur_side,
                            "price": mark_px,
                            "pnl_usd": closed_ev.get("pnl_usd", 0.0) if isinstance(closed_ev, dict) else 0.0,
                        }
                    )

            # 按精确权重由高到低建仓：TargetNotional_i = Equity * w_i* * L_CTA + 智能 Maker / TWAP 执行规划
            ranked_targets = sorted(raw_desired.items(), key=lambda kv: -kv[1]["norm_weight"])
            exec_plans_meta: list[dict[str, Any]] = []
            for sym, info in ranked_targets:
                mark_px = float(marks.get(sym) or 0.0)
                if mark_px <= 0.0:
                    continue
                side = info["side"]
                norm_w = float(info["norm_weight"])
                ax_ov = info["alpha_x"]
                target_notional = round(equity_now * norm_w * base_gross_lev, 2)
                if target_notional < 10.0:
                    continue
                # 逐仓合约杠杆仅做保证金安全垫（硬上限 <=3x），把强平线推到 >30% 以外，与真实风险彻底解耦
                iso_lev = min(CTA_HARD_LEVERAGE_CAP, 3 if (norm_w * base_gross_lev) > 0.65 else 2)

                atr_pct = float(atr_pcts.get(sym) or 0.012)
                stop_dist = max(0.012, min(0.045, atr_pct * 2.2))
                expected_rr = float(ax_ov.get("expected_rr") or 2.4)
                tp_dist = stop_dist * expected_rr
                off_bps = max(1.5, float(ax_ov.get("maker_offset_bps") or 2.0))
                sym_bars = panel.get(sym) or []
                bar_dv = float(sym_bars[-1].get("qv") or (float(sym_bars[-1].get("v") or 0.0) * mark_px)) if sym_bars else 0.0
                vol_prof = [float(b.get("v") or 0.0) for b in sym_bars[-8:]]
                exec_plan = plan_cta_execution_slices(
                    symbol=sym,
                    side="BUY" if side == "LONG" else "SELL",
                    order_notional_usd=target_notional,
                    ref_price=mark_px,
                    bar_dollar_volume=bar_dv,
                    recent_vol_profile=vol_prof,
                    market="crypto",
                    is_protective_exit=False,
                    base_maker_offset_bps=off_bps,
                    ts=ref_now,
                )
                exec_plans_meta.append({
                    "symbol": sym,
                    "order_mode": exec_plan["order_mode"],
                    "slice_count": exec_plan["slice_count"],
                    "saved_friction_bps": exec_plan["saved_friction_bps"],
                    "window_state": exec_plan["timing_guard"]["window_state"],
                })
                maker_px = float(exec_plan["limit_price"])
                if side == "LONG":
                    stop_px = round(mark_px * (1.0 - stop_dist), 6)
                    tp_px = round(mark_px * (1.0 + tp_dist), 6)
                else:
                    stop_px = round(mark_px * (1.0 + stop_dist), 6)
                    tp_px = round(mark_px * (1.0 - tp_dist), 6)

                conviction = min(96.0, max(72.0, 68.0 + norm_w * 55.0))
                sig = AlphaXSignal(
                    symbol=sym,
                    venue_id=vid,
                    regime=str(ax_ov["regime"]),
                    action=side,
                    conviction=round(conviction, 1),
                    expected_rr=expected_rr,
                    entry_price=round(mark_px, 6),
                    maker_limit_price=maker_px,
                    stop_price=stop_px,
                    take_profit_price=tp_px,
                    stop_dist_pct=round(stop_dist * 100.0, 3),
                    recommended_leverage=iso_lev,
                    rationale=(
                        f"纯数学CTA权重 {norm_w*100:.1f}% × 组合目标波动率杠杆 {gross_lev:.2f}x"
                        f" (目标名义 ${target_notional:.0f} · {exec_plan['order_mode']} {exec_plan['slice_count']}片 省{exec_plan['saved_friction_bps']:.1f}bp) | {ax_ov['note']}"
                    ),
                )
                sig_dict = sig.to_dict()
                sig_dict["target_weight_pct"] = round(norm_w * 100.0, 2)
                sig_dict["target_notional_usd"] = target_notional
                sig_dict["cta_gross_leverage"] = gross_lev
                sig_dict["execution_plan"] = exec_plan
                signals_out.append(sig_dict)

                if sym in (fsm.state.get("positions") or {}):
                    continue
                pos = fsm.try_open_from_signal(
                    sig,
                    leverage_override=min(CTA_HARD_LEVERAGE_CAP, int(iso_lev)),
                    max_risk_pct=3.5,
                    target_notional_usd=target_notional,
                    allow_high_leverage_sandbox=False,
                    maker_entry=(off_bps > 0.0),
                    funding_interval_sec=int(live_funding_intervals_sec.get(sym) or 28_800),
                    now=ref_now,
                )
                if isinstance(pos, dict) and pos.get("ok") and isinstance(pos.get("position"), dict):
                    opened.append(pos["position"])

        # 补齐其余未入围标的的观望信号
        seen_sig_syms = {s["symbol"] for s in signals_out}
        for sym in target_syms:
            if sym in seen_sig_syms or sym not in marks:
                continue
            signals_out.append(
                {
                    "symbol": sym,
                    "venue_id": vid,
                    "regime": "CTA_AX_HOLD",
                    "action": "HOLD",
                    "conviction": 50.0,
                    "expected_rr": 0.0,
                    "entry_price": round(float(marks[sym]), 6),
                    "recommended_leverage": 2,
                    "rationale": "纯数学 CTA 截面评分未达目标持仓门槛，Alpha-X 保持空仓观望",
                }
            )

        cta_oos = cta_res.get("stage_b_oos_20") or {}
        fsm.state["engine"] = "pure_math_cta_alphax_v2"
        fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
        fsm.state["execution_mode"] = "paper"
        fsm.state["kill_switch"] = kill_active
        fsm.state["trade_scope"] = "crypto_major"
        fsm.state["leverage_mode"] = "cta_vol_target"
        fsm.state["active_universe"] = list(panel.keys())
        fsm.state["last_signals"] = signals_out[:12]
        fsm.state["last_atr_pcts"] = {k: round(v * 100.0, 3) for k, v in atr_pcts.items()}
        fsm.state["cta_meta"] = {
            "recipe_id": recipe["id"],
            "frozen_strategy_version": CTA_FROZEN_VERSION,
            "frozen_param_hash": frozen_param_hash,
            "cta_hard_leverage_cap": CTA_HARD_LEVERAGE_CAP,
            "interval": interval,
            "rebalance_bars": int(recipe["rebalance_bars"]),
            "last_rebalance_bar_ts": latest_closed_ts,
            "last_rebalance_utc": now_iso,
            "rebalance_skipped_cooldown": False,
            "next_rebalance_in_min": round(rebal_cooldown_sec / 60.0, 1),
            "chop_filtered_symbols": chop_filtered,
            "chronos_cascade_blocked": chronos_blocked,
            "rmt_overlay": rmt_overlay,
            "oos_sharpe": round(float(cta_oos.get("sharpe") or 0.0), 3),
            "oos_return_pct": round(float(cta_oos.get("total_return_pct") or 0.0), 2),
            "targets_count": len(raw_desired),
            "updated_utc": now_iso,
            "feed": "binance_vision_no451",
            "derivs_sources": sorted(deriv_sources_seen) if deriv_sources_seen else ["none"],
            "derivatives_active": bool(cta_res.get("derivatives_active")),
            "derivatives_coverage_pct": float(cta_res.get("derivatives_coverage_pct") or 0.0),
            "multi_horizon_enabled": bool(cta_res.get("multi_horizon_enabled", True)),
            "funding_crowding_damped_count": int(cta_res.get("funding_crowding_damped_count") or 0),
            "pyramiding_enabled": bool(recipe.get("enable_pyramiding", True)),
            "maker_only_entry": True,
            "live_funding_rates_pct": live_funding_rates_pct,
            "live_funding_intervals_sec": live_funding_intervals_sec,
            "exposure_scale": round(exposure_scale, 4),
            "final_gross_weight": round(final_gross_weight, 4),
            "base_gross_leverage": base_gross_lev,
            "effective_gross_leverage": gross_lev,
            "vol_targeting": vol_lev_info,
            "cluster_risk_budget": live_cluster_summary,
            "orthogonal_carry": cta_res.get("orthogonal_carry_attribution") or {},
            "execution_guard": exec_plans_meta if not kill_active and not bool(fsm.state.get("dd_circuit_latched")) else [],
            "alpha_x_fusion": True,
        }
        fsm.save()
        report = build_attribution_report(fsm.state)
        return {
            "ok": True,
            "venue": vid,
            "strategy_mode": "pure_math_cta",
            "execution_mode": "paper",
            "rebalanced": True,
            "kill_switch": kill_active,
            "exchange_profile": ex_prof.to_dict(),
            "state": fsm.state,
            "attribution": report,
            "step_events": step_events,
            "opened": opened,
            "live_executions": [],
            "live_errors": [],
        }
