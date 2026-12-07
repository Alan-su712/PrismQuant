"""PrismQuant 统一策略库注册表（在线模拟盘模式与 H1–H35 严格回测索引）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE
from quant_system.strategy.baa_canary import BAA_G4_UNIVERSE, compute_baa_weights_from_bars
from quant_system.strategy.causal_leader_80_20 import (
    CAUSAL_LEADER_UNIVERSE,
    compute_causal_leader_weights_from_bars,
)
from quant_system.strategy.core_satellite_etf import (
    CORE_SATELLITE_UNIVERSE,
    compute_core_satellite_weights_from_bars,
)
from quant_system.strategy.etf_dual_momentum import (
    ETF_DUAL_MOMENTUM_UNIVERSE,
    compute_target_weights_from_bars,
)
from quant_system.strategy.ml_etf_allocator import ML_ETF_UNIVERSE, compute_ml_etf_weights_from_bars
from quant_system.strategy.prior_ml_etf import PRIOR_ETF_UNIVERSE, compute_prior_ml_etf_weights_from_bars
from quant_system.strategy.us_industry_momentum import INDUSTRY_UNIVERSE, compute_industry_weights_from_bars
from quant_system.strategy.us_vol_managed_core import H7_UNIVERSE, compute_vol_core_weights_from_bars
from quant_system.tradfi_kernel import PrismFlowKernel

CORE_INDEX_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ")

PRISMFLOW_AST_UNIVERSE: tuple[str, ...] = (
    "SPY", "QQQ", "IWM", "TLT", "GLD", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "SHY",
)

# 美股纯数学 CTA 12 龙头高流动池 + SHY 现金防御垫
PURE_MATH_CTA_UNIVERSE: tuple[str, ...] = (
    "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "AVGO", "TSLA", "AMD", "GLD", "SHY",
)

# 跨 7 大行业 50 只高流动性美股龙头（供 broad_quant_50 机构宽基 2%/股 分散多因子引擎使用）
BROAD_QUANT_50_UNIVERSE: tuple[str, ...] = (
    # Technology & Semiconductors (12)
    "AAPL", "MSFT", "NVDA", "AVGO", "ORCL", "CRM", "AMD", "ADBE", "CSCO", "QCOM", "TXN", "INTU",
    # Communication & Consumer Discretionary (10)
    "AMZN", "GOOGL", "META", "NFLX", "TSLA", "HD", "MCD", "BKNG", "LOW", "TJX",
    # Healthcare & Life Sciences (8)
    "LLY", "UNH", "JNJ", "ABBV", "MRK", "TMO", "ABT", "ISRG",
    # Financials (8)
    "JPM", "V", "MA", "BAC", "GS", "MS", "BLK", "SPGI",
    # Industrials & Aerospace (6)
    "GE", "CAT", "RTX", "HON", "UNP", "ETN",
    # Consumer Staples & Energy (6)
    "WMT", "COST", "PG", "KO", "XOM", "CVX",
)

DEFAULT_UNIVERSE: tuple[str, ...] = (
    "SPY", "QQQ", "IWM", "DIA", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL",
)

TargetFn = Callable[[dict, list[str]], dict[str, float]]


@dataclass(frozen=True)
class StrategySpec:
    name: str
    label_cn: str
    universe: tuple[str, ...]
    max_positions: int
    max_position_pct: float
    defensive_symbol: str
    intraday_stop_loss_pct: float
    history_days: int
    validated: bool
    research_id: str
    paper_only: bool
    target_fn: TargetFn | None
    asset_kind: str = "etf_basket"  # "etf_basket" | "single_stock" | "broad_equities"


def _baa_target(bars: dict, _held: list[str]) -> dict[str, float]:
    weights, state, _canary = compute_baa_weights_from_bars(bars)
    if state == "insufficient":
        return {}
    return weights if weights else {"SHY": 1.0}


def _vol_core_target(bars: dict, _held: list[str]) -> dict[str, float]:
    weights, _info = compute_vol_core_weights_from_bars(bars)
    return weights


def _industry_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _ranked = compute_industry_weights_from_bars(bars, held)
    return weights


def _dual_mom_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _ranked = compute_target_weights_from_bars(bars, held)
    return weights


def _ml_etf_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _ranked = compute_ml_etf_weights_from_bars(bars, held)
    return weights


def _core_sat_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _info = compute_core_satellite_weights_from_bars(bars, held)
    return weights


def _prior_ml_etf_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _ranked = compute_prior_ml_etf_weights_from_bars(bars, held)
    return weights


def _causal_leader_target(bars: dict, held: list[str]) -> dict[str, float]:
    weights, _info = compute_causal_leader_weights_from_bars(bars, held)
    return weights


def _prismflow_ast_target(bars: dict, held: list[str]) -> dict[str, float]:
    """调用 PrismFlow-TradFi 内核生成在线目标组合权重，历史不足或异常时安全回退。"""
    non_empty = {sym: seq for sym, seq in (bars or {}).items() if seq}
    if not non_empty:
        return {}
    max_len = max(len(seq) for seq in non_empty.values())
    if max_len < 16:
        return {}
    current_weights = {s: 1.0 / max(len(held), 1) for s in held} if held else None
    try:
        res = PrismFlowKernel().evaluate_live_targets(
            non_empty,
            manifest="prismflow_qvm_momentum",
            current_weights=current_weights,
        )
    except Exception:
        return {"SHY": 1.0}
    req_lb = int(res.get("required_lookback", 16))
    if max_len < req_lb:
        return {}
    raw = res.get("target_weights") or {}
    weights = {str(sym): float(w) for sym, w in raw.items() if float(w) > 1e-6}
    return weights if weights else {"SHY": 1.0}


def _cap_and_normalize_weights(raw: dict[str, float], *, max_weight: float = 0.03) -> dict[str, float]:
    """迭代截断单票上限并再分配，确保每只股票严格 <= max_weight（如 3%）、总权重 <= 1.0。"""
    clean = {str(k).upper(): float(v) for k, v in raw.items() if float(v) > 1e-8}
    if not clean:
        return {}
    cap = max(0.01, min(1.0, float(max_weight)))
    # 若标的数 * cap <= 1.0，每只直接受 cap 限制（剩余自然留现金）
    if len(clean) * cap <= 1.0 + 1e-9:
        tot = sum(clean.values())
        return {k: round(min(cap, v / tot), 6) for k, v in clean.items()}

    weights = {k: v / sum(clean.values()) for k, v in clean.items()}
    for _ in range(12):
        over = {k for k, w in weights.items() if w > cap + 1e-9}
        if not over:
            break
        excess = sum(weights[k] - cap for k in over)
        for k in over:
            weights[k] = cap
        under = [k for k in weights if k not in over and weights[k] < cap - 1e-9]
        if not under or excess <= 1e-12:
            break
        under_sum = sum(weights[k] for k in under)
        for k in under:
            weights[k] += excess * (weights[k] / under_sum if under_sum > 1e-12 else 1.0 / len(under))
    return {k: round(min(cap, w), 6) for k, w in weights.items() if w > 1e-5}


def _broad_quant_50_target(bars: dict, held: list[str]) -> dict[str, float]:
    """机构级 50 股宽基分散多因子：PrismFlow RMT 谱去噪 + 单票 <= 3% 硬帽（目标 ~2%/股）。"""
    non_empty = {str(sym).upper(): seq for sym, seq in (bars or {}).items() if seq}
    if not non_empty:
        return {}
    max_len = max(len(seq) for seq in non_empty.values())
    if max_len < 16:
        return {}
    current_weights = {s: 1.0 / max(len(held), 1) for s in held} if held else None
    raw: dict[str, float] = {}
    try:
        res = PrismFlowKernel().evaluate_live_targets(
            non_empty,
            manifest="prismflow_qvm_momentum",
            current_weights=current_weights,
        )
        req_lb = int(res.get("required_lookback", 16))
        if max_len < req_lb:
            return {}
        raw = {str(k).upper(): float(v) for k, v in (res.get("target_weights") or {}).items() if float(v) > 1e-6}
    except Exception:  # noqa: BLE001
        raw = {}

    # 若核输出集中度过高或标的数不足，按可用池做温和等权底仓混合以保证宽基分散度（单票目标 ~2%）
    avail = [s for s in BROAD_QUANT_50_UNIVERSE if s in non_empty and len(non_empty[s]) >= 16]
    if not avail:
        avail = sorted(non_empty.keys())
    if len(raw) < min(20, len(avail)):
        eq = 1.0 / max(1, len(avail))
        blended = {s: 0.60 * eq + 0.40 * raw.get(s, 0.0) for s in avail}
    else:
        blended = raw
    capped = _cap_and_normalize_weights(blended, max_weight=0.03)
    return capped if capped else {"SHY": 1.0}


def _pure_math_cta_target(bars: dict, held: list[str]) -> dict[str, float]:
    """美股纯数学 CTA 正式引擎：直连研究台 cta_engine（截面动量 × 时序动量 × 协方差收缩 QP × HMM）。"""
    del held
    non_empty = {str(sym).upper(): seq for sym, seq in (bars or {}).items() if seq and str(sym).upper() != "SHY"}
    if len(non_empty) < 2:
        return {"SHY": 1.0}

    panel: dict[str, list[dict[str, float | int]]] = {}
    for sym, seq in non_empty.items():
        rows: list[dict[str, float | int]] = []
        for idx, b in enumerate(seq[-360:]):
            if isinstance(b, dict):
                t_val = int(b.get("t") or b.get("time") or (idx + 1) * 86400)
                o = float(b.get("o") or b.get("open") or 0.0)
                h = float(b.get("h") or b.get("high") or o)
                l = float(b.get("l") or b.get("low") or o)
                c = float(b.get("c") or b.get("close") or o)
                v = float(b.get("v") or b.get("volume") or 0.0)
            else:
                ts_obj = getattr(b, "timestamp", None)
                t_val = int(ts_obj.timestamp()) if hasattr(ts_obj, "timestamp") else (idx + 1) * 86400
                o = float(getattr(b, "open", 0.0) or 0.0)
                h = float(getattr(b, "high", o) or o)
                l = float(getattr(b, "low", o) or o)
                c = float(getattr(b, "close", o) or o)
                v = float(getattr(b, "volume", 0.0) or 0.0)
            if c > 0.0:
                rows.append({"t": t_val, "o": o if o > 0 else c, "h": max(h, c), "l": min(l, c) if l > 0 else c, "c": c, "v": max(0.0, v)})
        if len(rows) >= 35:
            panel[sym] = rows

    if len(panel) < 2:
        return {}

    # 默认采用经 OOS 验真的 low_friction_mtf_v1 配方；若研究台影子盘已部署美股配方则自动继承其参数
    recipe: dict[str, float | int | bool] = {
        "top_k": 4,
        "w_csmom": 0.35,
        "w_tsmom": 0.35,
        "w_orderflow": 0.20,
        "w_oi_fr": 0.10,
        "rebalance_bars": 12,
        "no_trade_band": 0.05,
        "mtf_trend_filter": True,
        "high_vol_scale": 0.35,
    }
    try:
        import json as _json
        from quant_system.paths import RUNTIME as _RT

        sp_file = _RT / "research_os" / "shadow_paper_state.json"
        if sp_file.is_file():
            sp_data = _json.loads(sp_file.read_text(encoding="utf-8"))
            sp_rcp = sp_data.get("recipe") if isinstance(sp_data, dict) else None
            sp_interval = str(sp_rcp.get("interval") or "").strip().lower() if isinstance(sp_rcp, dict) else ""
            if (
                isinstance(sp_rcp, dict)
                and str(sp_rcp.get("market") or "").startswith("tradfi")
                and sp_interval == "1d"
            ):
                for rk in ("top_k", "rebalance_bars"):
                    if rk in sp_rcp:
                        recipe[rk] = int(sp_rcp[rk])
                for rk in ("w_csmom", "w_tsmom", "w_orderflow", "w_oi_fr", "no_trade_band", "high_vol_scale"):
                    if rk in sp_rcp:
                        recipe[rk] = float(sp_rcp[rk])
                if "mtf_trend_filter" in sp_rcp:
                    recipe["mtf_trend_filter"] = bool(sp_rcp["mtf_trend_filter"])
    except Exception:  # noqa: BLE001
        pass

    try:
        from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline

        res = run_pure_math_cta_pipeline(
            panel,
            market="tradfi",
            interval="1d",
            top_k=int(recipe["top_k"]),
            allow_short=False,
            w_csmom=float(recipe["w_csmom"]),
            w_tsmom=float(recipe["w_tsmom"]),
            w_orderflow=float(recipe["w_orderflow"]),
            w_oi_fr=float(recipe["w_oi_fr"]),
            rebalance_bars=int(recipe["rebalance_bars"]),
            no_trade_band=float(recipe["no_trade_band"]),
            mtf_trend_filter=bool(recipe["mtf_trend_filter"]),
            high_vol_scale=float(recipe["high_vol_scale"]),
        )
        raw_w: dict[str, float] = {}
        alloc_rows = res.get("latest_live_allocation") or res.get("latest_sim_allocation") or []
        for item in alloc_rows:
            if str(item.get("side") or "").upper() == "LONG":
                sym_u = str(item.get("symbol") or "").upper()
                wt = float(item.get("weight_pct") or 0.0) / 100.0
                if sym_u and wt > 1e-4:
                    raw_w[sym_u] = wt
        if not raw_w:
            return {"SHY": 1.0}
        capped = _cap_and_normalize_weights(raw_w, max_weight=0.32)
        tot = sum(capped.values())
        if tot > 0.95:
            scale = 0.95 / tot
            capped = {k: round(v * scale, 6) for k, v in capped.items()}
        # 接入实验室纯数学只读风控叠加层（RMT Fisher-Rao 体制阀 × 十维数学流形危机阀 × OPRA GEX / SEC 8-K 避险阀）
        try:
            from quant_system.strategy.lab_risk_overlay import apply_tradfi_lab_risk_overlay

            capped, _ = apply_tradfi_lab_risk_overlay(capped, panel)
        except Exception:  # noqa: BLE001
            pass
        return capped if capped else {"SHY": 1.0}
    except Exception:  # noqa: BLE001
        return {"SHY": 1.0}


STRATEGY_REGISTRY: dict[str, StrategySpec] = {
    "pure_math_cta": StrategySpec(
        name="pure_math_cta",
        label_cn="纯数学 CTA 动量风控引擎（截面选强 × 时序动量 × 协方差收缩 QP × HMM）",
        universe=PURE_MATH_CTA_UNIVERSE,
        max_positions=6,
        max_position_pct=0.32,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.075,
        history_days=260,
        validated=False,
        research_id="pure-math-cta-v1",
        paper_only=True,
        target_fn=_pure_math_cta_target,
        asset_kind="broad_equities",
    ),
    "intraday_pulse": StrategySpec(
        name="intraday_pulse",
        label_cn="PrismPulse-US 美股 20 股秒级微观动量与 VWAP 脉冲短线引擎（1s 盯盘 · 快进快出）",
        universe=ALPHA_STOCK_UNIVERSE,
        max_positions=4,
        max_position_pct=0.26,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.012,
        history_days=14,
        validated=False,
        research_id="prismpulse-us-1s",
        paper_only=True,
        target_fn=None,
        asset_kind="single_stock",
    ),
    "core_index": StrategySpec(
        name="core_index",
        label_cn="核心指数 SPY/QQQ 各50%",
        universe=CORE_INDEX_UNIVERSE,
        max_positions=2,
        max_position_pct=0.60,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=0,
        validated=False,
        research_id="default",
        paper_only=False,
        target_fn=None,
        asset_kind="etf_basket",
    ),
    "broad_quant_50": StrategySpec(
        name="broad_quant_50",
        label_cn="机构宽基 50 股分散多因子 1.0（每只约 2% · 单票硬帽 3% · RMT 谱去噪）",
        universe=BROAD_QUANT_50_UNIVERSE,
        max_positions=50,
        max_position_pct=0.03,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=260,
        validated=False,
        research_id="broad-50-rmt",
        paper_only=True,
        target_fn=_broad_quant_50_target,
        asset_kind="broad_equities",
    ),
    "alpha_stock_swing": StrategySpec(
        name="alpha_stock_swing",
        label_cn="高弹性美股 20 股波段择时 1.0（十维实验流形·SE-SymEvo符号自进化·CSEvo三轨赛马·1.35×顺风）",
        universe=ALPHA_STOCK_UNIVERSE,
        max_positions=3,
        max_position_pct=0.58,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.085,
        history_days=760,
        validated=False,
        research_id="alpha-swing-paper",
        paper_only=True,
        target_fn=None,
        asset_kind="single_stock",
    ),
    "prismflow_ast_rmt": StrategySpec(
        name="prismflow_ast_rmt",
        label_cn="PrismFlow 张量 AST 与 RMT 谱去噪多因子（自研内核）",
        universe=PRISMFLOW_AST_UNIVERSE,
        max_positions=5,
        max_position_pct=0.35,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=260,
        validated=False,
        research_id="prismflow-v1",
        paper_only=True,
        target_fn=_prismflow_ast_target,
        asset_kind="single_stock",
    ),
    "causal_leader_80_20": StrategySpec(
        name="causal_leader_80_20",
        label_cn="因果龙头 80/20 SPY/QQQ+SHY（前向模拟观察）",
        universe=CAUSAL_LEADER_UNIVERSE,
        max_positions=2,
        max_position_pct=0.85,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H35-obs",
        paper_only=True,
        target_fn=_causal_leader_target,
    ),
    "ml_etf_allocator": StrategySpec(
        name="ml_etf_allocator",
        label_cn="ML ETF 元配置器（未验收）",
        universe=ML_ETF_UNIVERSE,
        max_positions=3,
        max_position_pct=0.50,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=900,
        validated=False,
        research_id="H15",
        paper_only=True,
        target_fn=_ml_etf_target,
    ),
    "core_satellite_etf": StrategySpec(
        name="core_satellite_etf",
        label_cn="核心-卫星机制自适应 ETF（未验收）",
        universe=CORE_SATELLITE_UNIVERSE,
        max_positions=4,
        max_position_pct=0.65,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H20",
        paper_only=True,
        target_fn=_core_sat_target,
    ),
    "prior_ml_etf": StrategySpec(
        name="prior_ml_etf",
        label_cn="先验锚定 31-ETF ML（未验收）",
        universe=PRIOR_ETF_UNIVERSE,
        max_positions=4,
        max_position_pct=0.40,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=900,
        validated=False,
        research_id="H21",
        paper_only=True,
        target_fn=_prior_ml_etf_target,
    ),
    "us_industry_momentum": StrategySpec(
        name="us_industry_momentum",
        label_cn="美股细分行业动量（未验收）",
        universe=INDUSTRY_UNIVERSE,
        max_positions=3,
        max_position_pct=0.45,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H9",
        paper_only=True,
        target_fn=_industry_target,
    ),
    "baa_canary": StrategySpec(
        name="baa_canary",
        label_cn="BAA 金丝雀（低回撤，未通过收益验收）",
        universe=BAA_G4_UNIVERSE,
        max_positions=3,
        max_position_pct=1.0,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H5",
        paper_only=True,
        target_fn=_baa_target,
    ),
    "us_vol_managed_core": StrategySpec(
        name="us_vol_managed_core",
        label_cn="美股波动率管理（未验收）",
        universe=H7_UNIVERSE,
        max_positions=2,
        max_position_pct=1.0,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H7",
        paper_only=True,
        target_fn=_vol_core_target,
    ),
    "etf_dual_momentum": StrategySpec(
        name="etf_dual_momentum",
        label_cn="ETF双动量（未验收）",
        universe=ETF_DUAL_MOMENTUM_UNIVERSE,
        max_positions=2,
        max_position_pct=0.60,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=430,
        validated=False,
        research_id="H2",
        paper_only=True,
        target_fn=_dual_mom_target,
    ),
    "intraday": StrategySpec(
        name="intraday",
        label_cn="1分钟日内（未验收）",
        universe=DEFAULT_UNIVERSE,
        max_positions=2,
        max_position_pct=0.60,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.08,
        history_days=0,
        validated=False,
        research_id="intraday",
        paper_only=True,
        target_fn=None,
        asset_kind="single_stock",
    ),
}

AUDIT_REGISTRY: dict[str, str] = {
    "h35": "quant_system.backtest.options_barbell_convexity_audit",
    "h34": "quant_system.backtest.options_cross_index_leaps_audit",
    "h33": "quant_system.backtest.options_gmm_convexity_audit",
    "h32": "quant_system.backtest.options_leaps_regime_audit",
    "h31": "quant_system.backtest.pit_qgm_form4_fusion_audit",
    "h30": "quant_system.backtest.pit_sec_form4_insider_audit",
    "h29": "quant_system.backtest.options_core_vrp_overlay_audit",
    "h28": "quant_system.backtest.options_vrp_put_spread_audit",
    "h27": "quant_system.backtest.pit_qvm_credit_overlay_audit",
    "h26": "quant_system.backtest.all_us_stocks_ml_audit",
    "h25": "quant_system.backtest.all_us_stocks_trend_audit",
    "h24": "quant_system.backtest.pit_constrained_pillar_ml_audit",
    "h23": "quant_system.backtest.us_broad800_qvm_audit",
    "h22": "quant_system.backtest.pit_qvm_payout_audit",
    "h21": "quant_system.backtest.prior_ml_etf_audit",
    "h20": "quant_system.backtest.core_satellite_etf_audit",
    "h19": "quant_system.backtest.pit_four_pillar_audit",
    "h18": "quant_system.backtest.pit_ml_quintile_cls_audit",
    "h17": "quant_system.backtest.pit_ml_fund_decay_audit",
    "h16": "quant_system.backtest.pit_megacap_trend_audit",
    "h15": "quant_system.backtest.ml_etf_allocator_audit",
    "h14": "quant_system.backtest.pit_ml_ensemble_3m_audit",
    "h13": "quant_system.backtest.pit_ml_gbdt_audit",
    "h12": "quant_system.backtest.pit_ml_ridge_audit",
    "h11": "quant_system.backtest.pit_pead_mcap_audit",
    "h10": "quant_system.backtest.pit_residual_momentum_audit",
    "h9": "quant_system.backtest.us_industry_momentum_audit",
    "h8": "quant_system.backtest.pit_short_term_reversal_audit",
    "h7": "quant_system.backtest.us_vol_managed_core_audit",
    "h6": "quant_system.backtest.pit_quality_accel_trend_audit",
    "h5": "quant_system.backtest.baa_canary_audit",
    "h4": "quant_system.backtest.pit_quality_compounders_audit",
    "h3": "quant_system.backtest.pit_fip_momentum_audit",
    "h2": "quant_system.backtest.etf_dual_momentum_audit",
    "h1": "quant_system.backtest.pit_momentum_audit",
}


def strategy_choices() -> list[str]:
    return list(STRATEGY_REGISTRY.keys())
