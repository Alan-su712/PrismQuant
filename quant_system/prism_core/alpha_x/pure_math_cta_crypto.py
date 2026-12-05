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

import json
import math
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from quant_system.dashboard.kline_service import fetch_market_klines
from quant_system.paths import KILL_SWITCH_PATH
from quant_system.prism_core.alpha_x.execution_fsm import (
    ConvexityExecutionFSM,
    build_attribution_report,
)
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.prism_core.exchanges.registry import get_exchange_profile
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.runtime_config import DEFAULT_CRYPTO_UNIVERSE, load_runtime_config

_DEFAULT_CTA_RECIPE: dict[str, Any] = {
    "id": "low_friction_mtf_v1",
    "label_cn": "纯数学 CTA × Alpha-X 双核（目标波动率自适应杠杆）",
    "interval": "15m",
    "w_csmom": 0.35,
    "w_tsmom": 0.35,
    "w_orderflow": 0.20,
    "w_oi_fr": 0.10,
    "top_k": 3,
    "rebalance_bars": 12,
    "no_trade_band": 0.05,
    "mtf_trend_filter": True,
    "high_vol_scale": 0.35,
    "allow_short": True,
    "target_vol_ann": 0.30,
    "min_gross_leverage": 0.30,
    "max_gross_leverage": 1.80,
}

_BARS_PER_YEAR_15M = 365.0 * 96.0


def _http_get_json(url: str, timeout: float = 3.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrismQuant-PureMathCTA-AlphaX/2.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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


def _fetch_one_vision_klines(sym: str, interval: str, limit: int) -> list[dict[str, Any]]:
    """直连全球免 451 的 data-api.binance.vision 拉取单币 K 线，失败自动回退 fetch_market_klines。"""
    su = str(sym).strip().upper()
    if not su:
        return []
    url = (
        "https://data-api.binance.vision/api/v3/klines"
        f"?symbol={urllib.parse.quote(su)}&interval={urllib.parse.quote(interval)}&limit={int(limit)}"
    )
    try:
        rows = _http_get_json(url, timeout=3.0)
        if isinstance(rows, list) and rows:
            clean: list[dict[str, Any]] = []
            for r in rows:
                if not isinstance(r, (list, tuple)) or len(r) < 6:
                    continue
                t = int(r[0]) // 1000
                o, h, l, cl, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
                if t > 0 and cl > 0:
                    clean.append({"t": t, "o": o, "h": h, "l": l, "c": cl, "v": v})
            if len(clean) >= 40:
                return clean
    except Exception:
        pass
    try:
        res = fetch_market_klines(market="crypto", symbol=su, interval=interval, limit=limit)
        raw = list(res.get("candles") or [])
        clean2: list[dict[str, Any]] = []
        for c in raw:
            t = int(c.get("t") or c.get("time") or 0)
            o = float(c.get("o") or c.get("open") or 0.0)
            h = float(c.get("h") or c.get("high") or o)
            l = float(c.get("l") or c.get("low") or o)
            cl = float(c.get("c") or c.get("close") or o)
            v = float(c.get("v") or c.get("volume") or 0.0)
            if t > 0 and cl > 0:
                clean2.append({"t": t, "o": o, "h": h, "l": l, "c": cl, "v": v})
        if len(clean2) >= 40:
            return clean2
    except Exception:
        pass
    return []


def _fetch_crypto_cta_panel(
    symbols: Sequence[str],
    *,
    interval: str = "15m",
    limit: int = 240,
) -> dict[str, list[dict[str, Any]]]:
    """并发直连免 451 节点拉取多币种 15m K 线面板（~1-2 秒完成）。"""
    syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    panel: dict[str, list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(syms)))) as pool:
        futs = {sym: pool.submit(_fetch_one_vision_klines, sym, interval, limit) for sym in syms}
        for sym, fut in futs.items():
            try:
                rows = fut.result(timeout=8.0)
                if len(rows) >= 40:
                    panel[sym] = rows
            except Exception:
                continue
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

    # 线性回撤平滑缩仓（6% 开始降档，16% 降至 0.45x）
    dd = max(0.0, float(current_drawdown_pct or 0.0))
    if dd <= 6.0:
        dd_scale = 1.0
    elif dd >= 16.0:
        dd_scale = 0.45
    else:
        dd_scale = 1.0 - ((dd - 6.0) / 10.0) * 0.55

    l_raw = float(target_vol_ann) / max(sigma_p_ann, 0.12)
    l_eff = max(float(min_leverage), min(float(max_leverage), l_raw * hmm_scale * dd_scale))

    return {
        "gross_leverage": round(l_eff, 3),
        "portfolio_vol_ann_pct": round(sigma_p_ann * 100.0, 2),
        "target_vol_ann_pct": round(target_vol_ann * 100.0, 1),
        "vol_ratio_short_long": round(vol_ratio, 2),
        "hmm_high_vol": bool(hmm_high_vol),
        "hmm_scale": round(hmm_scale, 2),
        "dd_scale": round(dd_scale, 2),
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
    if signed_z >= 2.15:
        # 顺势方向短期已严重拉伸，Alpha-X 防追高护盾介入：温和缩仓 + 挂更深 Maker 限价接针
        return {
            "regime": "CTA_AX_OVEREXT_GUARD",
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
            "weight_mult": 1.12,
            "expected_rr": 2.8,
            "maker_offset_bps": 1.5,
            "ker_15m": round(ker, 3),
            "bb_z": round(bb_z, 2),
            "note": f"Alpha-X趋势共振(KER={ker:.2f}·增益1.12x·2.8R凸性)",
        }
    if ker < 0.16:
        # 极低效率锯齿震荡市：Alpha-X 自动收敛仓位至 0.82x 降磨损
        return {
            "regime": "CTA_AX_CHOP_DAMP",
            "weight_mult": 0.82,
            "expected_rr": 2.1,
            "maker_offset_bps": 4.0,
            "ker_15m": round(ker, 3),
            "bb_z": round(bb_z, 2),
            "note": f"Alpha-X锯齿阻尼(KER={ker:.2f}·降噪0.82x)",
        }
    return {
        "regime": "CTA_AX_TREND_ALIGN",
        "weight_mult": 1.0,
        "expected_rr": 2.4,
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
    fsm = ConvexityExecutionFSM(
        vid,
        state_path=state_path,
        attribution_path=attribution_path,
        initial_capital_usd=cap,
        risk_profile=prof,
    )

    cfg_uni = tuple(getattr(rt_cfg, "crypto_universe", ()) or DEFAULT_CRYPTO_UNIVERSE)
    held_syms = [str(s).upper() for s in (fsm.state.get("positions") or {}).keys()]
    raw_syms = list(symbols) if symbols else list(cfg_uni)
    target_syms = list(dict.fromkeys([*(str(s).upper() for s in raw_syms if str(s).strip()), *held_syms]))[:12]

    recipe = dict(_DEFAULT_CTA_RECIPE)
    interval = str(recipe.get("interval") or "15m")

    if panel_override is not None:
        panel: dict[str, list[dict[str, Any]]] = {
            str(k).upper(): [dict(x) for x in v] for k, v in panel_override.items() if v
        }
    else:
        panel = _fetch_crypto_cta_panel(target_syms, interval=interval, limit=240)

    if len(panel) < 2:
        raise RuntimeError(f"纯数学 CTA 加密行情面板不足（可用 {len(panel)} 标的，至少需 2 标的）")

    # 汇总最新实时中间价（优先免 451 盘口，兜底 K 线最后一根收盘）
    marks: dict[str, float] = {}
    if marks_override is not None:
        marks = {str(k).upper(): float(v) for k, v in marks_override.items() if float(v) > 0}
    else:
        marks = _fetch_binance_vision_mids(list(panel.keys()))
    atr_pcts: dict[str, float] = {}
    for sym, bars in panel.items():
        if sym not in marks and bars:
            marks[sym] = float(bars[-1]["c"])
        atr_pcts[sym] = _calc_atr_pct(bars)

    # 1) Alpha-X FSM 持仓实时盯市与服务端止损 / 1.65R 保本 / 半仓锁利 / ATR 移动止盈巡检
    step_events = fsm.update_positions(marks, atr_pcts, now=ref_now)
    equity_now = max(100.0, float(fsm.state.get("equity_usd") or cap))
    cur_dd_pct = float(fsm.state.get("current_drawdown_pct") or 0.0)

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
        rebalance_bars=int(recipe["rebalance_bars"]),
        no_trade_band=float(recipe["no_trade_band"]),
        mtf_trend_filter=bool(recipe["mtf_trend_filter"]),
        high_vol_scale=float(recipe["high_vol_scale"]),
    )
    if not cta_res.get("ok"):
        raise RuntimeError(str(cta_res.get("error") or "纯数学 CTA 权重求解失败"))

    # 3) 融合 Alpha-X 战术微结构评估 + 组合目标波动率自适应总杠杆求解
    raw_desired: dict[str, dict[str, Any]] = {}
    signed_weights_for_vol: dict[str, float] = {}
    for item in cta_res.get("latest_sim_allocation") or []:
        sym = str(item.get("symbol") or "").upper()
        side = str(item.get("side") or "").upper()
        wt_pct = abs(float(item.get("weight_pct") or 0.0))
        if sym in marks and side in {"LONG", "SHORT"} and wt_pct >= 3.0:
            ax_ov = evaluate_alpha_x_microstructure_overlay(panel[sym], side)
            adj_wt = (wt_pct / 100.0) * float(ax_ov["weight_mult"])
            raw_desired[sym] = {
                "side": side,
                "cta_weight_pct": wt_pct,
                "adj_weight_raw": adj_wt,
                "alpha_x": ax_ov,
            }
            signed_weights_for_vol[sym] = adj_wt if side == "LONG" else -adj_wt

    # 将 CTA × Alpha-X 融合权重归一化为相对配置比例（Sum|w_i*| = 1.0），总敞口由目标波动率杠杆 gross_lev 唯一精准统筹，避免双重缩仓
    tot_adj = sum(v["adj_weight_raw"] for v in raw_desired.values())
    if tot_adj > 1e-9:
        for info in raw_desired.values():
            info["norm_weight"] = info["adj_weight_raw"] / tot_adj
    else:
        for info in raw_desired.values():
            info["norm_weight"] = 0.0

    vol_lev_info = compute_cta_vol_target_leverage(
        panel,
        signed_weights_for_vol,
        target_vol_ann=float(recipe["target_vol_ann"]),
        min_leverage=float(recipe["min_gross_leverage"]),
        max_leverage=float(recipe["max_gross_leverage"]),
        current_drawdown_pct=cur_dd_pct,
    )
    gross_lev = float(vol_lev_info["gross_leverage"])
    if leverage_override is not None and leverage_override > 0:
        gross_lev = min(float(recipe["max_gross_leverage"]), max(0.30, float(leverage_override) * 0.5))

    # 4) 按纯数学 CTA × Alpha-X 精确目标名义仓位执行调仓
    opened: list[dict[str, Any]] = []
    signals_out: list[dict[str, Any]] = []

    if not kill_active and not bool(fsm.state.get("dd_circuit_latched")):
        cur_positions = dict(fsm.state.get("positions") or {})
        for sym, pos in cur_positions.items():
            tgt = raw_desired.get(sym)
            cur_side = str(pos.get("side") or "").upper()
            mark_px = float(marks.get(sym) or pos.get("mark_price") or 0.0)
            if mark_px <= 0.0:
                continue
            if tgt is None or tgt["side"] != cur_side:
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

        # 按精确权重由高到低建仓：TargetNotional_i = Equity * w_i* * L_CTA
        ranked_targets = sorted(raw_desired.items(), key=lambda kv: -kv[1]["norm_weight"])
        for sym, info in ranked_targets:
            mark_px = float(marks.get(sym) or 0.0)
            if mark_px <= 0.0:
                continue
            side = info["side"]
            norm_w = float(info["norm_weight"])
            ax_ov = info["alpha_x"]
            target_notional = round(equity_now * norm_w * gross_lev, 2)
            # 逐仓合约杠杆仅做保证金安全垫（2x~3x），把强平线推到 >30% 以外，与真实风险彻底解耦
            iso_lev = 3 if (norm_w * gross_lev) > 0.65 else 2

            atr_pct = float(atr_pcts.get(sym) or 0.012)
            stop_dist = max(0.012, min(0.045, atr_pct * 2.2))
            expected_rr = float(ax_ov.get("expected_rr") or 2.4)
            tp_dist = stop_dist * expected_rr
            off_bps = float(ax_ov.get("maker_offset_bps") or 2.0) / 10_000.0
            if side == "LONG":
                stop_px = round(mark_px * (1.0 - stop_dist), 6)
                tp_px = round(mark_px * (1.0 + tp_dist), 6)
                maker_px = round(mark_px * (1.0 - off_bps), 6)
            else:
                stop_px = round(mark_px * (1.0 + stop_dist), 6)
                tp_px = round(mark_px * (1.0 - tp_dist), 6)
                maker_px = round(mark_px * (1.0 + off_bps), 6)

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
                    f" (目标名义 ${target_notional:.0f}) | {ax_ov['note']}"
                ),
            )
            sig_dict = sig.to_dict()
            sig_dict["target_weight_pct"] = round(norm_w * 100.0, 2)
            sig_dict["target_notional_usd"] = target_notional
            sig_dict["cta_gross_leverage"] = gross_lev
            signals_out.append(sig_dict)

            if sym in (fsm.state.get("positions") or {}):
                continue
            pos = fsm.try_open_from_signal(
                sig,
                leverage_override=iso_lev,
                max_risk_pct=3.5,
                target_notional_usd=target_notional,
                now=ref_now,
            )
            if isinstance(pos, dict) and pos.get("ok") is not False and "symbol" in pos:
                opened.append(pos)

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
        "interval": interval,
        "oos_sharpe": round(float(cta_oos.get("sharpe") or 0.0), 3),
        "oos_return_pct": round(float(cta_oos.get("total_return_pct") or 0.0), 2),
        "targets_count": len(raw_desired),
        "updated_utc": now_iso,
        "feed": "binance_vision_no451",
        "vol_targeting": vol_lev_info,
        "alpha_x_fusion": True,
    }
    fsm.save()
    report = build_attribution_report(fsm.state)
    return {
        "ok": True,
        "venue": vid,
        "strategy_mode": "pure_math_cta",
        "execution_mode": "paper",
        "kill_switch": kill_active,
        "exchange_profile": ex_prof.to_dict(),
        "state": fsm.state,
        "attribution": report,
        "step_events": step_events,
        "opened": opened,
        "live_executions": [],
        "live_errors": [],
    }
