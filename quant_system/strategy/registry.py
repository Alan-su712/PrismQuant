"""PrismQuant 统一策略库注册表（在线模拟盘模式与 H1–H35 严格回测索引）。"""

from __future__ import annotations

from dataclasses import dataclass
import math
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

CORE_INDEX_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ")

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

# 全天候双动量避风港 HRP 股票池：50 只美股核心龙头 + 四大避风港 ETF（SHY/IEF/TLT/GLD）
ALLWEATHER_SAFE_HAVEN_SYMBOLS: tuple[str, ...] = ("SHY", "IEF", "TLT", "GLD")
ALLWEATHER_HRP_UNIVERSE: tuple[str, ...] = tuple(
    dict.fromkeys((*BROAD_QUANT_50_UNIVERSE, *ALLWEATHER_SAFE_HAVEN_SYMBOLS))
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
    is_custom: bool = False
    source_file: str = ""
    summary: str = ""
    label_en: str = ""
    llm_required: bool = True
    rebalance_mode: str = "monthly"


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


def _cap_and_normalize_weights(raw: dict[str, float], *, max_weight: float = 0.03) -> dict[str, float]:
    """迭代截断单票上限并在超满仓时压缩归一，确保每只股票严格 <= max_weight、总权重 <= 1.0。

    降杠保真红线（P0-13）：
    - 当上游（如 pure_math_cta / apply_tradfi_lab_risk_overlay）已给出低总敞口防御权重
      （0 < sum(raw) <= 1.0）时，严禁除以 sum(raw) 强行拉回 100% 满仓！仅按单票 max_weight
      截断，剩余权重自然留作现金。
    - 仅当 sum(raw) > 1.0（例如原始正打分或超满仓权重）时，才按比例归一并迭代截断至 <= 1.0。
    """
    clean = {
        str(k).upper(): float(v)
        for k, v in raw.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 1e-8
    }
    if not clean:
        return {}
    cap = max(0.01, min(1.0, float(max_weight)))
    tot = sum(clean.values())

    # 已缩仓 / 合法低敞口权重（tot <= 1.0）：绝不放大总敞口，仅截断单票上限，剩余留现金
    if tot <= 1.0 + 1e-9:
        return {k: round(min(cap, v), 6) for k, v in clean.items() if min(cap, v) > 1e-5}

    # 总和 > 1.0（原始正打分或超满仓权重）：归一压缩至 <= 1.0
    if len(clean) * cap <= 1.0 + 1e-9:
        return {k: round(min(cap, v / tot), 6) for k, v in clean.items() if min(cap, v / tot) > 1e-5}

    weights = {k: v / tot for k, v in clean.items()}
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
    """机构级 50 股宽基分散多因子：Pure-Math CTA 评分叠加单票 <= 3% 硬帽（目标 ~2%/股）。"""
    non_empty = {str(sym).upper(): seq for sym, seq in (bars or {}).items() if seq}
    if not non_empty:
        return {}
    max_len = max(len(seq) for seq in non_empty.values())
    if max_len < 16:
        return {}
    try:
        raw = _pure_math_cta_target(non_empty, held)
        raw = {str(k).upper(): float(v) for k, v in raw.items() if float(v) > 1e-6 and str(k).upper() != "SHY"}
    except Exception:  # noqa: BLE001
        raw = {}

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
        return {}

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

    if len(panel) < 2 or len(panel) != len(non_empty):
        return {}

    # 默认采用经 OOS 验真的 low_friction_mtf_v1 配方；若研究台影子盘已部署美股配方则自动继承其参数
    recipe: dict[str, float | int | bool] = {
        "top_k": 4,
        "w_csmom": 0.35,
        "w_tsmom": 0.35,
        "w_orderflow": 0.20,
        "w_oi_fr": 0.10,
        "w_carry": 0.15,
        "corr_cluster_threshold": 0.70,
        "rebalance_bars": 12,
        "no_trade_band": 0.05,
        "mtf_trend_filter": True,
        "high_vol_scale": 0.35,
    }
    try:
        import json as _json
        from quant_system.paths import RUNTIME as _RT
        from quant_system.research_os.availability import timestamp_ceiling
        from quant_system.strategy.lab_risk_overlay import _daily_cutoff

        sp_file = _RT / "research_os" / "shadow_paper_state.json"
        if sp_file.is_file():
            sp_data = _json.loads(sp_file.read_text(encoding="utf-8"))
            sp_rcp = sp_data.get("recipe") if isinstance(sp_data, dict) else None
            sp_interval = str(sp_rcp.get("interval") or "").strip().lower() if isinstance(sp_rcp, dict) else ""
            if (
                isinstance(sp_rcp, dict)
                and sp_data.get("active") is True
                and str(sp_rcp.get("market") or "") in {"tradfi", "tradfi_50"}
                and sp_interval == "1d"
                and timestamp_ceiling(sp_data.get("deployed_utc")) < _daily_cutoff(panel).timestamp()
            ):
                updated = recipe.copy()
                for rk in ("top_k", "rebalance_bars"):
                    if rk in sp_rcp:
                        updated[rk] = int(sp_rcp[rk])
                for rk in ("w_csmom", "w_tsmom", "w_orderflow", "w_oi_fr", "w_carry", "corr_cluster_threshold", "no_trade_band", "high_vol_scale"):
                    if rk in sp_rcp:
                        updated[rk] = float(sp_rcp[rk])
                if "mtf_trend_filter" in sp_rcp:
                    updated["mtf_trend_filter"] = sp_rcp["mtf_trend_filter"]
                if isinstance(updated["mtf_trend_filter"], bool) and all(math.isfinite(v) for v in updated.values()):
                    recipe = updated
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
            w_carry=float(recipe["w_carry"]),
            corr_cluster_threshold=float(recipe["corr_cluster_threshold"]),
            rebalance_bars=int(recipe["rebalance_bars"]),
            no_trade_band=float(recipe["no_trade_band"]),
            mtf_trend_filter=bool(recipe["mtf_trend_filter"]),
            high_vol_scale=float(recipe["high_vol_scale"]),
        )
        raw_w: dict[str, float] = {}
        if res.get("ok") is not True:
            return {}
        alloc_rows = res.get("latest_live_allocation") or []
        for item in alloc_rows:
            sym_u = str(item.get("symbol") or "").upper()
            pct = item.get("weight_pct")
            if (item.get("side") != "LONG" or sym_u not in panel or sym_u in raw_w
                    or type(pct) not in (int, float) or not 0.0 < pct <= 100.0):
                return {}
            raw_w[sym_u] = pct / 100.0
        if not raw_w:
            return {}
        capped = _cap_and_normalize_weights(raw_w, max_weight=0.32)
        tot = sum(capped.values())
        if tot > 0.95:
            scale = 0.95 / tot
            capped = {k: round(v * scale, 6) for k, v in capped.items()}
        # 接入实验室纯数学只读风控叠加层（RMT Fisher-Rao 体制阀 × 十维数学流形危机阀 × OPRA GEX / SEC 8-K 避险阀）
        from quant_system.strategy.lab_risk_overlay import apply_tradfi_lab_risk_overlay

        capped, _ = apply_tradfi_lab_risk_overlay(capped, panel)
        return capped
    except Exception:  # noqa: BLE001
        return {}


def _bars_to_ohlcv_panel(
    bars: dict,
    *,
    max_bars: int = 120,
    exclude_symbols: set[str] | None = None,
) -> dict[str, list[dict[str, float | int]]]:
    """将 dict 或 Bar 对象行情序列规范化为风控叠加层兼容的 OHLCV dict 面板。"""
    excluded = {s.upper() for s in (exclude_symbols or set())}
    panel: dict[str, list[dict[str, float | int]]] = {}
    for raw_sym, seq in (bars or {}).items():
        sym = str(raw_sym).strip().upper()
        if not sym or sym in excluded or not seq:
            continue
        rows: list[dict[str, float | int]] = []
        for idx, b in enumerate(seq[-max_bars:]):
            if isinstance(b, dict):
                raw_t = b.get("t") if "t" in b else (b.get("ts") if "ts" in b else b.get("time"))
                try:
                    t_val = int(float(raw_t)) if raw_t is not None else (idx + 1) * 86400
                except (TypeError, ValueError):
                    t_val = (idx + 1) * 86400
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
            if math.isfinite(c) and c > 0.0:
                o_val = o if (math.isfinite(o) and o > 0.0) else c
                h_val = max(h, c) if math.isfinite(h) else c
                l_val = min(l, c) if (math.isfinite(l) and l > 0.0) else c
                v_val = max(0.0, v) if math.isfinite(v) else 0.0
                rows.append({"t": t_val, "o": o_val, "h": h_val, "l": l_val, "c": c, "v": v_val})
        if rows:
            panel[sym] = rows
    return panel


def _allweather_hrp_dual_mom_target(bars: dict, held: list[str]) -> dict[str, float]:
    """美股全天候双动量避风港 HRP：同源直连研究台 bridgewater_antonacci_allweather 实时权重引擎。

    降杠保真红线：
    - 若上游已返回低总敞口防御权重（0 < sum(raw) <= 1.0），绝不强行归一拉满 100%；
    - 经由 `apply_tradfi_lab_risk_overlay` 叠加 RMT / 流形 / GEX-8K 纯数学风控保护；
    - 缺少行情或有效目标时暂停调仓，只有明确计算出的防御权重才可换入 SHY。
    """
    del held
    non_empty = {
        str(sym).strip().upper(): seq
        for sym, seq in (bars or {}).items()
        if str(sym).strip() and seq
    }
    has_shy = "SHY" in non_empty
    if len(non_empty) < 2 or len(non_empty) != len(bars):
        return {}

    try:
        from quant_system.research_os.institutional_portfolio_engine import (
            compute_live_allweather_hrp_target_weights,
        )
        from quant_system.strategy.lab_risk_overlay import apply_tradfi_lab_risk_overlay
        raw = compute_live_allweather_hrp_target_weights(
            non_empty,
            vol_target_ann=0.10,
            max_positions=12,
            rebalance_bars=10,
        )
    except Exception:  # noqa: BLE001
        return {}

    if not isinstance(raw, dict) or not raw.keys() <= non_empty.keys():
        return {}
    clean_raw: dict[str, float] = {
        str(k).strip().upper(): float(v)
        for k, v in (raw or {}).items()
        if str(k).strip()
        and isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(float(v))
        and float(v) > 1e-4
    }
    if not clean_raw or len(clean_raw) != len(raw):
        return {}

    raw_tot = sum(clean_raw.values())
    if raw_tot > 1.0 + 1e-9:
        clean_raw = {k: round(v / raw_tot, 6) for k, v in clean_raw.items() if v / raw_tot > 1e-4}

    panel = _bars_to_ohlcv_panel(non_empty, max_bars=120, exclude_symbols={"SHY"})
    try:
        ov_weights, _diag = apply_tradfi_lab_risk_overlay(clean_raw, panel)
        overlaid = {
            str(k).strip().upper(): float(v)
            for k, v in ov_weights.items()
            if str(k).strip()
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and math.isfinite(float(v))
            and float(v) > 1e-4
        }
    except Exception:  # noqa: BLE001
        return {}

    if len(overlaid) != len(ov_weights):
        return {}
    if not has_shy:
        overlaid.pop("SHY", None)
    if not overlaid:
        return {}

    # SHY 作为避风港泊车资产允许最高 1.0；其余标的遵守 max_position_pct=0.50；绝不放大低总敞口
    capped: dict[str, float] = {}
    for sym, w in overlaid.items():
        cap_sym = 1.0 if sym == "SHY" else 0.50
        cw = round(min(cap_sym, max(0.0, float(w))), 6)
        if cw > 1e-4:
            capped[sym] = cw
    if not capped:
        return {}

    # 若风控叠加层新引入 SHY 导致标的数超过 max_positions=12，则优先保留 SHY 与权重最大的标的，且绝不放大总敞口
    if len(capped) > 12:
        items_sorted = sorted(
            capped.items(),
            key=lambda kv: (0 if kv[0] == "SHY" else 1, -kv[1], kv[0]),
        )
        capped = dict(items_sorted[:12])

    tot = sum(capped.values())
    if tot > 1.0 + 1e-9:
        scale = 1.0 / tot
        capped = {k: round(v * scale, 6) for k, v in capped.items() if v * scale > 1e-4}
    while capped and sum(capped.values()) > 1.0:
        top_sym = max(capped.keys(), key=lambda s: (capped[s], s))
        adj = round(max(0.0, capped[top_sym] - 1e-6), 6)
        if adj > 1e-4:
            capped[top_sym] = adj
        else:
            capped.pop(top_sym, None)
    return capped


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
    "allweather_hrp_dual_mom": StrategySpec(
        name="allweather_hrp_dual_mom",
        label_cn="全天候双动量避风港 HRP (Bridgewater×AQR)",
        label_en="All-Weather Dual-Mom HRP (Bridgewater×AQR)",
        universe=ALLWEATHER_HRP_UNIVERSE,
        max_positions=12,
        max_position_pct=0.50,
        defensive_symbol="SHY",
        intraday_stop_loss_pct=0.075,
        history_days=300,
        validated=False,
        research_id="p4-allweather-hrp-dual-mom",
        paper_only=True,
        target_fn=_allweather_hrp_dual_mom_target,
        asset_kind="broad_equities",
        llm_required=False,
        rebalance_mode="monthly",
        summary="Bridgewater 全天候风险平价 × Antonacci 双动量避风港（SHY/IEF/TLT/GLD）× 严格因果 HRP 与波动率目标（仅模拟盘）",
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
        label_cn="美股 20 股高弹性波段策略（纯数学因果 · 动量择时与风控）",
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
    f"h{i}": "quant_system.research_os.evidence_ledger"
    for i in range(35, 0, -1)
}


def strategy_choices() -> list[str]:
    return list(STRATEGY_REGISTRY.keys())


from quant_system.strategy.custom_loader import (  # noqa: E402
    bind_strategy_spec_factory,
    delete_custom_strategy as _delete_custom_strategy,
    read_custom_strategy_source as _read_custom_strategy_source,
    reload_custom_strategies as _reload_custom_strategies,
    render_custom_strategy_template,
    save_custom_strategy as _save_custom_strategy,
)

bind_strategy_spec_factory(StrategySpec)


def reload_user_strategies(user_dir=None) -> dict:
    """重新扫描 runtime/user_strategies/ 并热刷新 STRATEGY_REGISTRY。"""
    return _reload_custom_strategies(STRATEGY_REGISTRY, user_dir=user_dir)


def save_user_strategy(filename: str, code: str, user_dir=None) -> tuple[int, dict]:
    """校验并保存第三方/自定义 `.py` 策略，成功后自动热注册。"""
    return _save_custom_strategy(filename, code, STRATEGY_REGISTRY, user_dir=user_dir)


def delete_user_strategy(strategy_id: str, user_dir=None, *, expected: dict | None = None) -> tuple[int, dict]:
    """安全删除指定自定义策略并从注册表热卸载。"""
    return _delete_custom_strategy(strategy_id, STRATEGY_REGISTRY, user_dir=user_dir, expected=expected)


def read_user_strategy_source(identifier: str, user_dir=None) -> tuple[int, dict]:
    """安全读取指定自定义 `.py` 策略源码、元数据与 6 关安检报告。"""
    return _read_custom_strategy_source(identifier, STRATEGY_REGISTRY, user_dir=user_dir)


def get_custom_strategy_template() -> str:
    """返回开箱可用的标准自定义策略 `.py` 模板源码。"""
    return render_custom_strategy_template()


# 启动时自动扫描加载本机已存放的用户自定义策略（若目录不存在则零开销跳过）
reload_user_strategies()
