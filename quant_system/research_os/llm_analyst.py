"""PrismQuant Research OS 2.0 — LLM 只读量化科研审稿官（绝不替代数学下买卖单）。

核心职责：
- 仅消费结构化的真实统计产物（数据富度级别 L1/L2/L3、样本量、截面/动量 IC & ICIR、
  纯数学 CTA 80% 样本内 vs 20% 盲测 OOS 对照、HMM 分体制盈亏、实盘损耗拆解）；
- 通过项目统一 LLM 网关（DeepSeek / OpenAI / Gemini / Ollama）生成通俗易懂的中文科研诊断书；
- 严禁生成任何买卖指令、具体点位或做多/做空建议；若未配置 LLM 或超时，自动无缝切至确定性统计规则审稿兜底。
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime
from quant_system.research_os.autopsy_synthesizer import canonical_ast_hash
from quant_system.research_os.hmm_regime import canonicalize_market
from quant_system.runtime_config import LLM_PROVIDER_PRESETS, UserRuntimeConfig, load_runtime_config

_SYSTEM_PROMPT = """你是一位冷酷无情的量化「红队审讯官」（Red-Team Quant Interrogator）兼脏活累活副驾驶（绝不充当网格调参机器，更严禁喊单）。
你会收到一份由纯数学量化系统计算出的真实科研诊断快照（JSON），包含：
- 数据质量级别（L1 裸K / L2 真实订单流 / L3 完整订单流+持仓量+资金费率）与样本量；
- 多标的截面与动量因子表现、正交 Carry 腿归因与相关性聚类有效独立押注数 N_eff；
- 累计回测试验次数 cumulative_trials 与 DSR 惩罚、以及跨市场「一字不改」空间盲测结果；
- 模拟盘-回测重放逐笔对齐验毒报告与执行层（Maker / TWAP / 整点插针规避）省磨损统计。

严格红线（违反任一条直接判 REJECT）：
1. 严禁预测未来涨跌，严禁给出“现在买入/卖出/做多/做空某标的”或具体目标价建议。
2. 严禁建议“把均线或动量周期从 20 改成 23”这类历史参数曲线拟合伪进化；只能提出组合风控层、经济学正交因子、跨市场盲测与执行层省磨损方向的硬核假设。
3. 大模型自身存在先验记忆泄漏（已知 2020 放水、2022 加息、2024 AI/BTC 等历史剧本），必须主动警示并用跨市场盲测检验假设。
4. 必须严格输出合法 JSON 对象，且包含以下键：
{
  "grade": "PASS | CAUTION | REJECT",
  "headline": "一句话冷酷审讯结论（不超过36字）",
  "data_audit": "点评当前数据是否裸K、样本量是否足以支撑统计训练",
  "edge_diagnosis": "解读核心预测力（动量 × 经济学正交 Carry 腿 × N_eff 聚类分散）",
  "overfit_and_cost": "审讯累计试验 DSR 膨胀、跨市场盲测存活率、模拟盘对齐漂移与执行层摩擦",
  "regime_advice": "解读 HMM 4 种状态下策略在哪些行情赚钱、震荡期 Carry 如何补血",
  "next_math_hypotheses": ["组合风控/正交因子/跨市场盲测/执行层省磨损方向的可验证纯数学假设（3条）"],
  "next_experiment_directive": {
    "label_cn": "下一轮受控挑战者实验名（≤18字）",
    "rationale_cn": "为何构造该受控组合实验（聚焦降换手/正交Carry/防插针，绝非历史曲线拟合）",
    "rebalance_mode": "gp_dynamic | qp_static",
    "trend_response_mode": "man_ahl_bell | tanh",
    "rebalance_bars": 8,
    "no_trade_band": 0.04,
    "mtf_trend_filter": true,
    "use_elite_factors": true,
    "w_csmom": 0.35,
    "w_tsmom": 0.35,
    "w_orderflow": 0.15,
    "w_oi_fr": 0.05,
    "w_carry": 0.18
  }
}
"""

_CRYPTO_ONLY_MINING_FIELDS: frozenset[str] = frozenset({
    "funding_pressure",
    "funding_carry_ir",
    "oi_change_z",
    "oi_price_div",
    "funding_rate",
    "oi",
    "oi_change",
    "taker_ls_ratio",
    "taker_ls_z",
})

_COMMON_MINING_FIELDS_STR = (
    "close, open, high, low, volume, rv_14, ret_1, ret_5, vwap_dist, kaufman_er, "
    "orderflow_imbalance, buy_ratio, trade_count, amihud_illiq, np_entropy, "
    "mkt_ret, resid_ret_20, amihud_shock"
)
_CRYPTO_EXTRA_FIELDS_STR = "funding_pressure, funding_carry_ir, oi_change_z, oi_price_div"


def _build_factor_mining_system_prompt(*, is_tradfi: bool) -> str:
    """按资产域严格隔离构造因子挖掘系统提示词：美股域严禁出现加密衍生品字段名。"""
    if is_tradfi:
        fields_section = (
            f"- 通用与跨模态特征字段（仅限以下字段，严禁编造）：{_COMMON_MINING_FIELDS_STR}\n"
            "- 市场域硬约束：当前为美股/传统金融（TradFi）市场，严禁使用任何加密货币衍生品、永续资金费率或持仓量相关字段。"
        )
    else:
        fields_section = (
            f"- 通用与跨模态特征字段：{_COMMON_MINING_FIELDS_STR}\n"
            f"- 加密衍生品跨模态专属字段：{_CRYPTO_EXTRA_FIELDS_STR}"
        )
    return (
        "你是一位机构级量化 Alpha 因子研发科学家（只输出严格合法 JSON，绝不输出 Markdown 解释）。\n"
        "你的任务是：基于当前市场、周期、HMM 体制、法医尸检死因摘要（autopsy_reports）以及历史淘汰缺陷，"
        "提出 2~3 条具有清晰经济学逻辑（非窗口微调过拟合）、与现有精英因子（elite_formulas）正交回避、"
        "且绝不克隆墓地（graveyard_hashes）同构拓扑的新候选 2D 面板 AST 公式。\n\n"
        "严格允许使用的 AST 白名单算子：\n"
        "- 横截面算子：cs_rank(x), cs_zscore(x), cs_demean(x), cs_winsorize(x), cs_neutralize(x, risk)\n"
        "- 时序算子：ts_zscore(x, w), ts_ema(x, w), ts_mean(x, w), ts_std(x, w), ts_ret(x, w), "
        "ts_delta(x, w), ts_rank(x, w), ts_recency(x, w), ts_concentration(x, w), ts_corr(x, y, w), "
        "ts_slope(x, w), delay(x, d), kaufman_er(x, w), rsi(x, w)\n"
        "- 数学算子：s_log1p(x), log(x), clip(x, lo, hi), winsorize(x, k), abs(x), sign(x) 以及 + - * /\n"
        "严格允许使用的特征字段（禁止编造字段名）：\n"
        f"{fields_section}\n\n"
        "红队硬约束：\n"
        "1. 禁止仅通过微调均线或滚动窗口数字（如把 18 改为 22）来克隆墓地或历史已淘汰拓扑；\n"
        "2. 必须主动回避与 elite_formulas 高度共线的结构，优先组合横截面算子与跨模态相对特征（如 resid_ret_20, amihud_shock）；\n"
        "3. 针对 autopsy_reports 中标注 FRICTION_KILLED / REGIME_INVERTED / TAIL_CROWDED 的教训，显式控制换手、体制门控或波动阻尼。\n\n"
        "必须严格返回合法 JSON 对象：\n"
        "{\n"
        '  "candidates": [\n'
        "    {\n"
        '      "id": "llm_alpha_short_slug",\n'
        '      "name_cn": "简短中文因子名（≤14字）",\n'
        '      "name_en": "Short English Factor Name",\n'
        '      "formula": "合法单行 2D 面板 AST 表达式",\n'
        '      "rationale_cn": "一句话经济学逻辑（≤32字）",\n'
        '      "rationale_en": "One-sentence economic rationale"\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )


_FACTOR_MINING_SYSTEM_PROMPT = _build_factor_mining_system_prompt(is_tradfi=False)


def sanitize_llm_experiment_directive(raw: Any) -> dict[str, Any] | None:
    """对 LLM 输出的下一轮受控实验指令执行硬边界白名单钳制，防止越界参数污染调度器。"""
    if not isinstance(raw, dict):
        return None
    label_cn = str(raw.get("label_cn") or "").strip()[:28]
    rationale_cn = str(raw.get("rationale_cn") or "").strip()[:120]
    rebal_mode = str(raw.get("rebalance_mode") or "gp_dynamic").strip().lower()
    if rebal_mode not in {"qp_static", "gp_dynamic"}:
        rebal_mode = "gp_dynamic"
    trend_mode = str(raw.get("trend_response_mode") or "man_ahl_bell").strip().lower()
    if trend_mode not in {"tanh", "man_ahl_bell"}:
        trend_mode = "man_ahl_bell"

    def _clamp_f(val: Any, lo: float, hi: float, default: float) -> float:
        try:
            f = float(val)
        except Exception:
            return default
        if f != f:  # NaN
            return default
        return round(max(lo, min(hi, f)), 4)

    def _clamp_i(val: Any, lo: int, hi: int, default: int) -> int:
        try:
            iv = int(round(float(val)))
        except Exception:
            return default
        return max(lo, min(hi, iv))

    w_cs = _clamp_f(raw.get("w_csmom"), 0.05, 0.60, 0.35)
    w_ts = _clamp_f(raw.get("w_tsmom"), 0.05, 0.60, 0.35)
    w_of = _clamp_f(raw.get("w_orderflow"), 0.0, 0.45, 0.15)
    w_oi = _clamp_f(raw.get("w_oi_fr"), 0.0, 0.25, 0.05)
    w_sum = max(1e-6, w_cs + w_ts + w_of + w_oi)
    w_cs = round(w_cs / w_sum, 3)
    w_ts = round(w_ts / w_sum, 3)
    w_of = round(w_of / w_sum, 3)
    w_oi = round(max(0.0, 1.0 - w_cs - w_ts - w_of), 3)

    return {
        "id": f"llm_exp_{hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:6]}",
        "label_cn": label_cn or "LLM 自主受控挑战配方",
        "label_en": str(raw.get("label_en") or "LLM Directed Experiment").strip()[:36],
        "rationale_cn": rationale_cn or "由 LLM 审稿官基于上一轮真实归因自动构造的受控挑战实验",
        "rebalance_mode": rebal_mode,
        "trend_response_mode": trend_mode,
        "rebalance_bars": _clamp_i(raw.get("rebalance_bars"), 4, 24, 8),
        "no_trade_band": _clamp_f(raw.get("no_trade_band"), 0.0, 0.10, 0.04),
        "top_k": _clamp_i(raw.get("top_k"), 2, 6, 3),
        "mtf_trend_filter": bool(raw.get("mtf_trend_filter", True)),
        "recency_gate": bool(raw.get("recency_gate", False)),
        "use_elite_factors": bool(raw.get("use_elite_factors", True)),
        "w_csmom": w_cs,
        "w_tsmom": w_ts,
        "w_orderflow": w_of,
        "w_oi_fr": w_oi,
        "w_carry": _clamp_f(raw.get("w_carry"), 0.0, 0.30, 0.15),
        "origin": "llm_directed",
    }


def _extract_formula_identifiers(formula: str) -> set[str]:
    """解析 AST 提取表达式中引用的全部标识符（小写），用于美股域加密字段精准拦截。"""
    tree = ast.parse(formula, mode="eval")
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id.strip().lower())
    return names


def _is_local_url(url: str) -> bool:
    low = str(url or "").strip().lower()
    return any(host in low for host in ("127.0.0.1", "localhost", "0.0.0.0", "::1"))


def _infer_provider_from_url(base_url: str, fallback: str = "custom") -> str:
    low = str(base_url or "").strip().lower()
    if not low:
        return fallback
    if "api.deepseek.com" in low:
        return "deepseek"
    if "api.openai.com" in low:
        return "openai"
    if "openrouter.ai" in low:
        return "openrouter"
    if "generativelanguage.googleapis.com" in low:
        return "gemini"
    if "dashscope.aliyuncs.com" in low:
        return "qwen"
    if "siliconflow" in low:
        return "siliconflow"
    if ":11434" in low or "ollama" in low:
        return "ollama"
    return fallback


def _read_raw_runtime_config_dict(runtime_config_path: Path | None) -> dict[str, Any]:
    if runtime_config_path is None:
        return {}
    try:
        p = Path(runtime_config_path)
        if not p.is_file():
            return {}
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _clone_runtime_cfg(
    cfg: UserRuntimeConfig,
    *,
    provider: str,
    model: str = "",
    base_url: str = "",
) -> UserRuntimeConfig:
    cloned = copy.copy(cfg)
    prov = str(provider or "custom").strip().lower()
    if prov not in LLM_PROVIDER_PRESETS:
        prov = "custom"
    cloned.llm_provider = prov
    preset = LLM_PROVIDER_PRESETS[prov]
    cloned.llm_model = str(model or preset.get("default_model") or "").strip()[:128]
    cloned.llm_base_url = str(base_url or "").strip()
    return cloned


def _resolve_research_llm_routes(
    cfg: UserRuntimeConfig,
    *,
    runtime_config_path: Path | None,
    secrets_path: Path | None,
    eff_timeout: float,
    http_post: Any,
) -> list[dict[str, Any]]:
    """构建配置化大小脑双轨路由链：高阶大脑（Heavy） -> 主配置 -> 本地 Ollama 小脑。"""
    raw_json = _read_raw_runtime_config_dict(runtime_config_path)
    plug = cfg.plugin_overrides if isinstance(getattr(cfg, "plugin_overrides", None), Mapping) else {}

    def _pick_opt(key: str, env_key: str) -> Any:
        val = getattr(cfg, key, None)
        if val not in (None, ""):
            return val
        if key in plug and plug[key] not in (None, ""):
            return plug[key]
        if key in raw_json and raw_json[key] not in (None, ""):
            return raw_json[key]
        env_v = os.environ.get(env_key)
        if env_v not in (None, ""):
            return env_v
        return None

    heavy_enabled_raw = _pick_opt("research_heavy_llm_enabled", "PRISMQUANT_RESEARCH_HEAVY_LLM_ENABLED")
    heavy_enabled = True if heavy_enabled_raw is None else (
        str(heavy_enabled_raw).strip().lower() not in {"0", "false", "no", "off"}
    )
    heavy_url = str(_pick_opt("research_heavy_llm_base_url", "PRISMQUANT_RESEARCH_HEAVY_LLM_BASE_URL") or "").strip()
    heavy_model = str(_pick_opt("research_heavy_llm_model", "PRISMQUANT_RESEARCH_HEAVY_LLM_MODEL") or "").strip()
    heavy_provider = str(
        _pick_opt("research_heavy_llm_provider", "PRISMQUANT_RESEARCH_HEAVY_LLM_PROVIDER") or ""
    ).strip().lower()
    heavy_budget_exhausted = bool(getattr(cfg, "research_heavy_llm_budget_exhausted", False)) or bool(
        raw_json.get("research_heavy_llm_budget_exhausted", False)
    )
    cost_cap = float(getattr(cfg, "llm_cost_cap_usd", 10.0) or 0.0)
    heavy_within_budget = (cost_cap > 0.0) and (not heavy_budget_exhausted)

    routes: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def _append_route(tier: str, route_cfg: UserRuntimeConfig, timeout_s: float) -> None:
        prov = str(route_cfg.llm_provider or "").strip().lower()
        url = route_cfg.resolved_llm_base_url()
        model = route_cfg.resolved_llm_model()
        sig = (prov, url, model)
        if not url or not model or sig in seen_keys:
            return
        # 无 mock http_post 时提前做零开销密钥就绪检查，避免无 Key 云端路由无谓抛错
        if http_post is None and prov != "ollama":
            try:
                rt = resolve_llm_runtime(cfg=route_cfg, secrets_path=secrets_path)
                if not rt.get("ready"):
                    return
            except Exception:  # noqa: BLE001
                return
        seen_keys.add(sig)
        routes.append({
            "tier": tier,
            "cfg": route_cfg,
            "timeout": float(timeout_s),
            "provider": prov,
            "model": model,
            "url": url,
        })

    # 1) 显式配置的独立高阶大脑（research_heavy_llm_base_url / research_heavy_llm_model）优先路由
    if heavy_enabled and heavy_within_budget and (heavy_url or heavy_model):
        inferred_prov = heavy_provider or _infer_provider_from_url(
            heavy_url,
            fallback=(cfg.llm_provider if cfg.llm_provider != "ollama" else "custom"),
        )
        heavy_cfg = _clone_runtime_cfg(
            cfg,
            provider=inferred_prov,
            model=heavy_model or (cfg.resolved_llm_model() if inferred_prov == cfg.llm_provider else ""),
            base_url=heavy_url,
        )
        _append_route("heavy_brain", heavy_cfg, eff_timeout)

    # 2) 当前主配置路由（非本地云端旗舰 API 归类 heavy_brain，本地归类 local_ollama）
    if getattr(cfg, "llm_enabled", True):
        primary_url = cfg.resolved_llm_base_url()
        primary_is_cloud = (cfg.llm_provider != "ollama") and (not _is_local_url(primary_url))
        if (not primary_is_cloud) or heavy_within_budget:
            primary_tier = "heavy_brain" if primary_is_cloud else "local_ollama"
            _append_route(primary_tier, cfg, eff_timeout)

    # 3) 本地 Ollama 小脑无感兜底（当重脑离线/无 Key/超时时自动承接）
    ollama_cfg = _clone_runtime_cfg(cfg, provider="ollama", model="", base_url="")
    # 离线兜底场景收紧超时，避免本机未启动 Ollama 时阻塞主链路
    ollama_timeout = eff_timeout if http_post is not None else min(eff_timeout, 2.5)
    _append_route("local_ollama", ollama_cfg, ollama_timeout)

    return routes


def _build_panel_probe_context(*, market: str, interval: str, is_tradfi: bool) -> dict[str, Any]:
    """构造确定性 (48, 6) 2D 面板预检探针（含两段真实停牌掩码、跨模态与按域隔离特征）。"""
    import numpy as np

    rng = np.random.default_rng(202604)
    t_len, n_assets = 48, 6
    symbols = (
        ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL"]
        if is_tradfi
        else ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT", "LINKUSDT"]
    )
    timestamps = [1_700_000_000 + i * 3600 for i in range(t_len)]

    listed_mask = np.ones((t_len, n_assets), dtype=bool)
    tradable_mask = np.ones((t_len, n_assets), dtype=bool)
    # 注入两段真实停牌/零成交量缺口（任意时刻仍保留 >=5 个可交易资产，用于实测停牌隔离）
    tradable_mask[10:14, 1] = False
    tradable_mask[28:32, 4] = False

    mkt_shock = rng.normal(0.0, 0.008, size=(t_len, 1))
    betas = np.array([0.85, 1.05, 1.35, 0.95, 1.20, 0.90], dtype=np.float64)[None, :]
    idio = rng.normal(0.0, 0.011, size=(t_len, n_assets))
    step_log_ret = mkt_shock * betas + idio
    step_log_ret[0, :] = 0.0

    # 停牌期价格因果前向沿用最后真实收盘价（严禁 bfill），微结构/交易字段置 NaN
    close = np.zeros((t_len, n_assets), dtype=np.float64)
    base_px = np.array([100.0, 140.0, 80.0, 120.0, 65.0, 180.0], dtype=np.float64)
    close[0] = base_px
    for t in range(1, t_len):
        for j in range(n_assets):
            if tradable_mask[t, j]:
                close[t, j] = close[t - 1, j] * math.exp(float(step_log_ret[t, j]))
            else:
                close[t, j] = close[t - 1, j]

    open_px = close * np.exp(rng.normal(0.0, 0.003, size=(t_len, n_assets)))
    high_px = np.maximum(open_px, close) * (1.0 + rng.uniform(0.001, 0.009, size=(t_len, n_assets)))
    low_px = np.minimum(open_px, close) * (1.0 - rng.uniform(0.001, 0.009, size=(t_len, n_assets)))
    open_px[~tradable_mask] = close[~tradable_mask]
    high_px[~tradable_mask] = close[~tradable_mask]
    low_px[~tradable_mask] = close[~tradable_mask]

    volume = rng.uniform(500.0, 5000.0, size=(t_len, n_assets))
    volume[~tradable_mask] = 0.0

    ret_1 = np.zeros((t_len, n_assets), dtype=np.float64)
    ret_1[1:] = (close[1:] - close[:-1]) / np.maximum(close[:-1], 1e-6)
    ret_5 = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    ret_5[5:] = (close[5:] - close[:-5]) / np.maximum(close[:-5], 1e-6)

    rv_14 = rng.uniform(0.005, 0.028, size=(t_len, n_assets))
    vwap_dist = rng.normal(0.0, 0.012, size=(t_len, n_assets))
    kaufman_er = rng.uniform(0.12, 0.88, size=(t_len, n_assets))
    rsi_arr = rng.uniform(25.0, 75.0, size=(t_len, n_assets))
    ofi = rng.normal(0.0, 0.35, size=(t_len, n_assets))
    buy_ratio = rng.uniform(0.35, 0.65, size=(t_len, n_assets))
    trade_count = rng.uniform(50.0, 900.0, size=(t_len, n_assets))
    amihud_illiq = rng.uniform(0.01, 0.50, size=(t_len, n_assets))
    np_entropy = rng.uniform(0.20, 1.45, size=(t_len, n_assets))
    parkinson_vol = rng.uniform(0.004, 0.025, size=(t_len, n_assets))

    # 严格因果跨模态特征：当期 tradable 等权 mkt_ret、残差收益 resid_ret_20 与流动性冲击 amihud_shock
    mkt_ret_1d = np.zeros(t_len, dtype=np.float64)
    for t in range(t_len):
        vt = tradable_mask[t] & np.isfinite(ret_1[t])
        mkt_ret_1d[t] = float(np.mean(ret_1[t, vt])) if np.any(vt) else 0.0
    mkt_ret = np.repeat(mkt_ret_1d[:, None], n_assets, axis=1)
    resid_ret_20 = ret_1 - mkt_ret * betas
    amihud_shock = rng.uniform(0.4, 2.6, size=(t_len, n_assets))

    fields: dict[str, np.ndarray] = {
        "close": close,
        "open": open_px,
        "high": high_px,
        "low": low_px,
        "volume": volume,
        "ret_1": ret_1,
        "ret_5": ret_5,
        "rv_14": rv_14,
        "vwap_dist": vwap_dist,
        "kaufman_er": kaufman_er,
        "rsi": rsi_arr,
        "orderflow_imbalance": ofi,
        "buy_ratio": buy_ratio,
        "trade_count": trade_count,
        "amihud_illiq": amihud_illiq,
        "np_entropy": np_entropy,
        "parkinson_vol": parkinson_vol,
        "mkt_ret": mkt_ret,
        "resid_ret_20": resid_ret_20,
        "amihud_shock": amihud_shock,
    }

    if not is_tradfi:
        fields["funding_pressure"] = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        fields["funding_carry_ir"] = rng.normal(0.0, 0.8, size=(t_len, n_assets))
        fields["oi_change_z"] = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        fields["oi_price_div"] = rng.normal(0.0, 1.0, size=(t_len, n_assets))

    # 停牌位置屏蔽微观结构/跨模态/衍生品字段为 NaN（与真实 PanelFeatureBundle 契约一致）
    tradable_only = {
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
    }
    for fn in tradable_only:
        if fn in fields:
            fields[fn][~tradable_mask] = np.nan

    bundle_obj: Any = None
    try:
        from quant_system.research_os.panel_alpha_algebra import PanelFeatureBundle

        bundle_obj = PanelFeatureBundle(
            symbols=symbols,
            timestamps=timestamps,
            fields=fields,
            listed_mask=listed_mask,
            tradable_mask=tradable_mask,
            active_mask=tradable_mask.copy(),
            market="tradfi" if is_tradfi else "crypto",
            interval=str(interval or "1h"),
        )
    except Exception:  # noqa: BLE001
        bundle_obj = None

    return {
        "shape": (t_len, n_assets),
        "symbols": symbols,
        "timestamps": timestamps,
        "fields": fields,
        "listed_mask": listed_mask,
        "tradable_mask": tradable_mask,
        "bundle": bundle_obj,
        "market": "tradfi" if is_tradfi else "crypto",
    }


def _eval_panel_formula_safe(
    formula: str,
    fields: Mapping[str, Any],
    tradable_mask: Any,
) -> Any:
    """安全调用 2D 面板求值器；若 `compile_and_eval_panel_factor` 尚未就绪则退化为列级 2D 求值。"""
    import numpy as np

    try:
        from quant_system.research_os.factor_lab import compile_and_eval_panel_factor

        return compile_and_eval_panel_factor(formula, fields, tradable_mask=tradable_mask)
    except ImportError:
        from quant_system.research_os.factor_lab import compile_and_eval_factor

        sample = next(iter(fields.values()))
        t_len, n_assets = sample.shape
        out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
        for j in range(n_assets):
            col_fields = {k: v[:, j] for k, v in fields.items()}
            out[:, j] = compile_and_eval_factor(formula, col_fields)
        out[~np.asarray(tradable_mask, dtype=bool)] = np.nan
        return out


def _check_prefix_invariance_safe(
    formula: str,
    probe_ctx: Mapping[str, Any],
    *,
    check_points: tuple[int, ...] = (20, 36),
    atol: float = 1e-12,
) -> bool:
    """优先调用 `panel_alpha_algebra.verify_formula_prefix_invariance` 校验严格前缀因果不变性。"""
    import numpy as np

    bundle = probe_ctx.get("bundle")
    if bundle is not None:
        try:
            from quant_system.research_os.factor_lab import compile_and_eval_panel_factor as _panel_fn  # noqa: F401
            from quant_system.research_os.panel_alpha_algebra import verify_formula_prefix_invariance

            res = verify_formula_prefix_invariance(formula, bundle, check_points=check_points, atol=atol)
            return bool(res.get("passed", res.get("prefix_invariant", False)))
        except ImportError:
            pass

    # 若 panel 引擎尚未导入完成，内置同口径前缀篡改校验（1e7 / 1e-7 / NaN）绝不放行前视泄漏
    fields = probe_ctx["fields"]
    tmask = probe_ctx["tradable_mask"]
    base_out = _eval_panel_formula_safe(formula, fields, tmask)
    for cp in check_points:
        if cp < 1 or cp >= base_out.shape[0] - 1:
            continue
        prefix_base = base_out[: cp + 1]
        for fill_val in (1e7, 1e-7, math.nan):
            mut_fields = {}
            for k, mat in fields.items():
                copied = np.asarray(mat, dtype=np.float64).copy()
                copied[cp + 1 :, :] = fill_val
                mut_fields[k] = copied
            mut_out = _eval_panel_formula_safe(formula, mut_fields, tmask)
            if not bool(np.allclose(prefix_base, mut_out[: cp + 1], rtol=0.0, atol=atol, equal_nan=True)):
                return False
    return True


def _validate_candidate_on_2d_probe(
    formula: str,
    *,
    probe_ctx: Mapping[str, Any],
    is_tradfi: bool,
    existing_set: set[str],
    graveyard_hash_set: set[str],
    seen_hashes: set[str],
) -> tuple[bool, str, str]:
    """在 (48, 6) 2D 面板探针上执行全套当场闸口：AST 安全 + 市场隔离 + 墓地拦截 + 有限方差 + 前缀因果不变性。"""
    import numpy as np

    clean = str(formula or "").strip()
    if not clean or len(clean) > 240 or clean in existing_set:
        return False, "", "empty_too_long_or_duplicate"

    try:
        idents = _extract_formula_identifiers(clean)
    except SyntaxError:
        return False, "", "syntax_error"

    if is_tradfi and (idents & _CRYPTO_ONLY_MINING_FIELDS):
        return False, "", "tradfi_crypto_field_forbidden"

    canon_hash = canonical_ast_hash(clean)
    if canon_hash in graveyard_hash_set or canon_hash in seen_hashes:
        return False, canon_hash, "graveyard_or_isomorphic_clone"

    try:
        mat = np.asarray(
            _eval_panel_formula_safe(clean, probe_ctx["fields"], probe_ctx["tradable_mask"]),
            dtype=np.float64,
        )
    except Exception:  # noqa: BLE001
        return False, canon_hash, "ast_or_eval_error"

    expected_shape = probe_ctx["shape"]
    if mat.shape != expected_shape:
        return False, canon_hash, "invalid_panel_shape"
    if bool(np.any(np.isinf(mat))):
        return False, canon_hash, "non_finite_inf"

    tmask = np.asarray(probe_ctx["tradable_mask"], dtype=bool)
    tradable_vals = mat[tmask]
    fin_vals = tradable_vals[np.isfinite(tradable_vals)]
    if fin_vals.size < 18 or float(np.std(fin_vals)) <= 1e-12:
        return False, canon_hash, "degenerate_or_insufficient_finite"

    try:
        causal_ok = _check_prefix_invariance_safe(clean, probe_ctx, check_points=(20, 36), atol=1e-12)
    except Exception:  # noqa: BLE001
        return False, canon_hash, "causal_check_error"
    if not causal_ok:
        return False, canon_hash, "prefix_invariance_failed"

    return True, canon_hash, "ok"


def _deterministic_factor_blueprints(*, is_tradfi: bool, current_regime: str) -> list[dict[str, Any]]:
    """离线/无 Key/超时时的确定性经济学候选因子模板库（严格按资产域与体制排序）。"""
    reg = str(current_regime or "range").strip().lower()
    is_range = any(k in reg for k in ("range", "chop", "high_vol"))

    common_trend = [
        {
            "id": "tpl_resid_vol_mom",
            "name_cn": "特质残差风险调节动量",
            "name_en": "Idiosyncratic Residual Vol-Mom",
            "formula": "cs_zscore(ts_ema(resid_ret_20, 12) / (rv_14 + 0.001))",
            "rationale_cn": "剥离大盘共同 Beta 后用波动率标准化慢速特质趋势，降低系统性拥挤回撤。",
            "rationale_en": "Vol-normalized slow idiosyncratic momentum after stripping market beta.",
            "origin": "deterministic_template",
        },
        {
            "id": "tpl_ofi_steady_flow",
            "name_cn": "持续型订单流截面动量",
            "name_en": "Steady Order-Flow CS Momentum",
            "formula": "cs_zscore(ts_ema(orderflow_imbalance, 8) * (1.0 - ts_concentration(volume, 6)))",
            "rationale_cn": "用成交集中度过滤单根脉冲假突破，仅奖励持续平滑推进的主动买压。",
            "rationale_en": "Rewards smooth order-flow imbalance while filtering single-bar volume spikes.",
            "origin": "deterministic_template",
        },
    ]
    common_defensive = [
        {
            "id": "tpl_vwap_range_revert",
            "name_cn": "震荡态 VWAP 截面回归",
            "name_en": "Range-Gated VWAP CS Reversion",
            "formula": "-cs_zscore(ts_ema(vwap_dist, 6)) * (1.0 - kaufman_er(close, 16))",
            "rationale_cn": "使用因果效率比门控，在低效率震荡阶段做均价偏离横截面均值回归。",
            "rationale_en": "Applies causal Kaufman ER gating to harvest VWAP reversion in range regimes.",
            "origin": "deterministic_template",
        },
        {
            "id": "tpl_amihud_shock_rev",
            "name_cn": "波动中性化流动性冲击反转",
            "name_en": "Vol-Neutral Amihud Shock Reversal",
            "formula": "cs_neutralize(-cs_rank(amihud_shock) * cs_zscore(ret_5), rv_14)",
            "rationale_cn": "捕捉短期非流动性飙升引发的过度冲击错杀，并对实现波动率做横截面中性化。",
            "rationale_en": "Captures short-term illiquidity shock overreaction neutralized against volatility.",
            "origin": "deterministic_template",
        },
        {
            "id": "tpl_entropy_recency_cs",
            "name_cn": "低熵压缩量能近期度截面",
            "name_en": "Low-Entropy Volume Recency CS",
            "formula": "cs_zscore(-ts_zscore(np_entropy, 20) * (ts_recency(volume, 5) - 2.0))",
            "rationale_cn": "在收益分布熵压缩蓄势后捕捉资金重心向近期前移的横截面启动。",
            "rationale_en": "Detects cross-sectional ignition when volume recency rises out of low entropy.",
            "origin": "deterministic_template",
        },
    ]
    crypto_extra = [
        {
            "id": "tpl_funding_carry_slow",
            "name_cn": "慢周期资金费率套息拥挤反转",
            "name_en": "Slow Funding Carry Crowding Reversal",
            "formula": "cs_zscore(-ts_ema(funding_carry_ir, 12))",
            "rationale_cn": "平滑资金费率风险调整套息拥挤度，回避过度正费率透支并获取低换手顺风。",
            "rationale_en": "Fades crowded positive funding carry smoothly with low-turnover carry tailwind.",
            "origin": "deterministic_template",
        },
        {
            "id": "tpl_oi_div_vol_neutral",
            "name_cn": "波动中性化 OI 杠杆背离",
            "name_en": "Vol-Neutral OI-Price Divergence",
            "formula": "cs_neutralize(cs_zscore(ts_ema(oi_price_div, 10)), rv_14)",
            "rationale_cn": "识别健康趋势与滞涨堆杠杆背离，并通过波动率中性化控制高波尾部暴露。",
            "rationale_en": "Separates healthy trends from crowded leverage buildup, neutralized by rv_14.",
            "origin": "deterministic_template",
        },
    ]

    if is_range:
        ordered = list(common_defensive) + ([] if is_tradfi else list(crypto_extra)) + list(common_trend)
    else:
        ordered = list(common_trend) + ([] if is_tradfi else list(crypto_extra)) + list(common_defensive)
    return ordered


def _compact_autopsy_reports_for_prompt(autopsy_reports: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rep in (autopsy_reports or [])[:8]:
        if not isinstance(rep, Mapping):
            continue
        out.append({
            "formula": str(rep.get("formula") or "")[:140],
            "cause": str(rep.get("cause") or ""),
            "canonical_hash": str(rep.get("canonical_hash") or ""),
            "gross_hac_t": rep.get("gross_hac_t"),
            "ar1": rep.get("ar1"),
            "net_sharpe_is": rep.get("net_sharpe_is"),
            "dominant_regime": rep.get("dominant_regime"),
            "summary_cn": str(rep.get("summary_cn") or "")[:140],
        })
    return out


def propose_llm_factor_blueprints(
    *,
    market: str,
    interval: str,
    current_regime: str,
    existing_formulas: list[str] | None = None,
    pruned_summary: list[dict[str, Any]] | None = None,
    max_candidates: int = 3,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    use_llm: bool = True,
    http_post: Any = None,
    llm_timeout_seconds: float | None = None,
    autopsy_reports: list[dict[str, Any]] | None = None,
    elite_formulas: list[str] | None = None,
    graveyard_hashes: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """调用大小脑双轨 LLM（重脑优先 -> 本地 Ollama -> 确定性模板）提出新 AST 因子蓝图，并执行 (48, 6) 2D 面板严格预检。"""
    if not use_llm:
        return {"ok": False, "mode": "disabled", "blueprints": [], "rejected": 0}

    t0 = time.perf_counter()
    target_n = max(1, min(4, int(max_candidates)))
    is_tradfi = canonicalize_market(market) == "tradfi"

    probe_ctx = _build_panel_probe_context(market=market, interval=interval, is_tradfi=is_tradfi)
    existing_set = {str(x).strip() for x in (existing_formulas or []) if str(x).strip()}
    graveyard_hash_set = {str(h).strip().lower() for h in (graveyard_hashes or []) if str(h).strip()}
    elite_list = [str(f).strip() for f in (elite_formulas or []) if str(f).strip()][:12]
    compact_autopsy = _compact_autopsy_reports_for_prompt(autopsy_reports)

    def _filter_candidates(raw_cands: Sequence[Any], *, default_origin: str) -> tuple[list[dict[str, Any]], int, int, int]:
        accepted: list[dict[str, Any]] = []
        rejected = 0
        graveyard_blocked = 0
        causal_rejected = 0
        seen_hashes: set[str] = set()
        for idx, item in enumerate(raw_cands):
            if len(accepted) >= target_n:
                break
            if not isinstance(item, Mapping):
                rejected += 1
                continue
            formula = str(item.get("formula") or "").strip()
            ok_probe, canon_hash, reason_code = _validate_candidate_on_2d_probe(
                formula,
                probe_ctx=probe_ctx,
                is_tradfi=is_tradfi,
                existing_set=existing_set,
                graveyard_hash_set=graveyard_hash_set,
                seen_hashes=seen_hashes,
            )
            if not ok_probe:
                rejected += 1
                if reason_code == "graveyard_or_isomorphic_clone":
                    graveyard_blocked += 1
                elif reason_code in {"prefix_invariance_failed", "causal_check_error"}:
                    causal_rejected += 1
                continue

            existing_set.add(formula)
            seen_hashes.add(canon_hash)
            slug = hashlib.sha256(formula.encode("utf-8")).hexdigest()[:6]
            accepted.append({
                "id": str(item.get("id") or f"llm_gen_{slug}").strip()[:36] if default_origin != "llm_generated" else f"llm_gen_{slug}",
                "name_cn": str(item.get("name_cn") or f"LLM假设因子#{idx + 1}").strip()[:24],
                "name_en": str(item.get("name_en") or f"LLM Alpha #{idx + 1}").strip()[:36],
                "formula": formula,
                "rationale_cn": str(item.get("rationale_cn") or "LLM 基于体制与历史失败教训现造的 AST 候选假设").strip()[:100],
                "rationale_en": str(item.get("rationale_en") or "LLM-synthesized AST alpha hypothesis").strip()[:120],
                "origin": str(item.get("origin") or default_origin),
                "canonical_hash": canon_hash,
                "probe_verified": True,
            })
        return accepted, rejected, graveyard_blocked, causal_rejected

    route_errors: list[str] = []
    try:
        cfg = load_runtime_config(runtime_config_path) if runtime_config_path else load_runtime_config()
    except Exception as err:  # noqa: BLE001
        cfg = UserRuntimeConfig()
        route_errors.append(f"load_cfg:{type(err).__name__}")

    eff_timeout = (
        float(llm_timeout_seconds)
        if llm_timeout_seconds is not None and float(llm_timeout_seconds) > 0
        else min(float(getattr(cfg, "llm_timeout_seconds", 18.0) or 18.0), 18.0)
    )

    system_prompt = _build_factor_mining_system_prompt(is_tradfi=is_tradfi)
    ctx_payload: dict[str, Any] = {
        "market": "tradfi" if is_tradfi else str(market),
        "interval": interval,
        "current_hmm_regime": current_regime,
        "existing_formulas": [str(f) for f in (existing_formulas or [])[:12]],
        "elite_formulas_avoid_collinearity": elite_list,
        "autopsy_reports": compact_autopsy,
        "graveyard_blocked_hashes": sorted(graveyard_hash_set)[:24],
        "graveyard_instruction": "严禁通过微调窗口常数克隆已埋葬拓扑结构",
        "recent_pruned_or_weak": (pruned_summary or [])[:6],
        "target_count": target_n,
    }
    if is_tradfi:
        ctx_payload["market_domain_guard"] = "tradfi_only_no_crypto_derivatives"

    user_prompt = "请基于以下研究上下文生成新的经济学假设 2D 面板 AST 因子公式（JSON）：\n" + json.dumps(
        ctx_payload, ensure_ascii=False
    )

    routes = _resolve_research_llm_routes(
        cfg,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        eff_timeout=eff_timeout,
        http_post=http_post,
    )

    attempted_tiers: list[str] = []
    for route in routes:
        tier = str(route["tier"])
        attempted_tiers.append(tier)
        try:
            res = call_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                cfg=route["cfg"],
                secrets_path=secrets_path,
                max_tokens=640,
                temperature=0.45,
                timeout_seconds=float(route["timeout"]),
                http_post=http_post,
            )
            parsed = res.get("parsed")
            raw_cands = parsed.get("candidates") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            if not isinstance(raw_cands, list):
                raw_cands = []

            accepted, rejected, graveyard_blocked, causal_rejected = _filter_candidates(
                raw_cands, default_origin="llm_generated"
            )
            return {
                "ok": bool(accepted),
                "mode": "llm",
                "brain_tier": tier,
                "fallback_from": attempted_tiers[0] if len(attempted_tiers) > 1 else None,
                "provider": str(res.get("provider") or route["provider"]),
                "model": str(res.get("model") or route["model"]),
                "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
                "blueprints": accepted,
                "rejected": rejected,
                "graveyard_blocked": graveyard_blocked,
                "causal_rejected": causal_rejected,
                "probe_shape": list(probe_ctx["shape"]),
            }
        except Exception as err:  # noqa: BLE001
            route_errors.append(f"{tier}({route['provider']}): {type(err).__name__}: {err}")
            continue

    # 重脑与本地 Ollama 均不可用/超时/无 Key：100% 无感回退至经过同口径 2D 面板 + 因果校验的确定性模板
    tpl_cands = _deterministic_factor_blueprints(is_tradfi=is_tradfi, current_regime=current_regime)
    tpl_accepted, tpl_rejected, tpl_gy_blocked, tpl_causal_rejected = _filter_candidates(
        tpl_cands, default_origin="deterministic_template"
    )
    return {
        "ok": bool(tpl_accepted),
        "mode": "fallback_deterministic",
        "brain_tier": "deterministic_template",
        "fallback_from": attempted_tiers[0] if attempted_tiers else None,
        "provider": "deterministic_template",
        "model": "alpha_template_v2",
        "reason": "; ".join(route_errors) if route_errors else "no_llm_route_ready",
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
        "blueprints": tpl_accepted,
        "rejected": tpl_rejected,
        "graveyard_blocked": tpl_gy_blocked,
        "causal_rejected": tpl_causal_rejected,
        "probe_shape": list(probe_ctx["shape"]),
    }


def _blind_gate_decision(blind: Any) -> tuple[bool | None, bool]:
    """返回正式裁决和是否仅作可选参考。兼容未标注范围的旧版布尔裁决。"""
    if (not isinstance(blind, dict) or blind.get("ok") is not True
            or blind.get("status", "evaluated") != "evaluated"):
        return None, False
    scope = blind.get("validation_scope")
    hard = blind.get("is_hard_gate", True)
    if hard is not True or scope in ("manual_diagnostic", "cross_asset_reference"):
        return None, hard is False and scope == "cross_asset_reference" and blind.get("status") == "evaluated"
    verdict = blind.get("cross_market_passed")
    return verdict if type(verdict) is bool else None, False


def _build_red_team_interrogation(snapshot: dict[str, Any]) -> dict[str, Any]:
    """构建冷酷的 5 维红队审讯清单与硬核一票否决标记（纯确定性真实数值驱动）。"""
    cta = snapshot.get("cta_summary") or {}
    rich = snapshot.get("data_richness") or {}
    cumulative_trials = int(snapshot.get("cumulative_trials") or cta.get("n_trials_dsr") or 12)
    raw_eff_trials = snapshot.get("effective_trials")
    try:
        effective_trials = float(raw_eff_trials) if raw_eff_trials is not None else None
    except (TypeError, ValueError):
        effective_trials = None
    if effective_trials is not None and (not math.isfinite(effective_trials) or effective_trials <= 0.0):
        effective_trials = None

    sci_gates = snapshot.get("scientific_validation_gates")
    if not isinstance(sci_gates, dict):
        sci_gates = cta.get("scientific_validation_gates") if isinstance(cta.get("scientific_validation_gates"), dict) else None
    sci_gates_blocked = bool(isinstance(sci_gates, dict) and sci_gates.get("all_passed") is False)
    sci_block_reasons: list[str] = []
    if sci_gates_blocked and isinstance(sci_gates, dict):
        sci_block_reasons = [str(r).strip() for r in (sci_gates.get("block_reasons") or []) if str(r).strip()]
        if not sci_block_reasons:
            sci_block_reasons = ["SCIENTIFIC_VALIDATION_GATES_FAILED"]

    full_m = cta.get("stage_b_hifi_full") or {}
    oos_m = cta.get("stage_b_oos_20") or {}
    dsr_prob = full_m.get("dsr_prob")
    if type(dsr_prob) not in (int, float) or not math.isfinite(dsr_prob):
        dsr_prob = None
    oos_sr = float(oos_m.get("sharpe") or 0.0)

    cross_blind = snapshot.get("cross_market_blind", cta.get("cross_market_blind"))
    blind_verdict, optional = _blind_gate_decision(cross_blind)
    parity = snapshot.get("parity_audit") or cta.get("parity_audit")
    risk_layer = cta.get("portfolio_risk_layer") or {}
    carry_attr = cta.get("orthogonal_carry_attribution") or {}
    exec_opt = cta.get("execution_optimization") or {}

    items: list[dict[str, Any]] = []
    kill_reasons_cn: list[str] = []
    kill_reasons_en: list[str] = []

    # 1) 多重检验、统计窥探与四重科学硬门禁审讯
    eff_txt_cn = f"（有效试验 {effective_trials:.1f} 次）" if effective_trials is not None else ""
    eff_txt_en = f" (effective trials {effective_trials:.1f})" if effective_trials is not None else ""
    if dsr_prob is None:
        s1 = "WARN"
        d1_cn = "缺少全段 DSR 置信度，无法判定多重检验结果。"
        d1_en = "DSR —"
    elif cumulative_trials >= 30 and dsr_prob < 0.50:
        s1 = "WARN" if dsr_prob >= 0.30 else "KILL"
        d1_cn = f"累计回测试验已达 {cumulative_trials} 次{eff_txt_cn}，DSR 置信仅 {dsr_prob*100:.0f}%（< 50%），警惕“抛 1000 次硬币挑正面最多那次”的统计偷看。"
        d1_en = f"{cumulative_trials} cumulative trials{eff_txt_en} analyzed; DSR confidence only {dsr_prob*100:.0f}% (<50%) — high multiple-testing snooping risk."
        if s1 == "KILL":
            kill_reasons_cn.append("多重检验 DSR 过低")
            kill_reasons_en.append("Failed multiple-testing DSR gate")
    else:
        s1 = "PASS" if dsr_prob >= 0.55 else "WARN"
        d1_cn = f"累计计入 DSR 惩罚试验 {cumulative_trials} 次{eff_txt_cn}，当前 DSR 置信 {dsr_prob*100:.0f}%。"
        d1_en = f"Cumulative DSR trial count: {cumulative_trials}{eff_txt_en}; deflated Sharpe confidence {dsr_prob*100:.0f}%."

    if sci_gates_blocked:
        s1 = "KILL"
        reason_joined = ", ".join(sci_block_reasons[:6])
        d1_cn += f" 科学验证四重硬门禁未通过（拦截项：{reason_joined}），一票否决！"
        d1_en += f" Blocked by scientific validation gates ({reason_joined}) — automatic KILL."
        kill_reasons_cn.append(f"科学验证硬门禁未通过({', '.join(sci_block_reasons[:4])})")
        kill_reasons_en.append(f"Failed scientific validation gates ({', '.join(sci_block_reasons[:4])})")
    elif isinstance(sci_gates, dict) and sci_gates.get("all_passed") is True:
        d1_cn += " 已通过反退化 / Purged WF / CPCV-PBO / DSR-HLZ 四重科学硬门禁。"
        d1_en += " Passed anti-degeneracy, Purged WF, CPCV-PBO, and DSR-HLZ scientific gates."
    items.append({
        "id": "multiple_testing_snooping",
        "title_cn": "1. 多重检验与统计偷看审讯",
        "title_en": "1. Multiple-Testing Data Snooping Audit",
        "status": s1,
        "detail_cn": d1_cn,
        "detail_en": d1_en,
    })

    # 2) LLM 先验记忆泄漏警戒审讯
    if blind_verdict is True:
        s2 = "PASS"
        d2_cn = "虽使用 LLM 语料截止日前历史行情（2020–2024），但该策略已通过跨市场「一字不改」空间盲测，先验记忆泄漏风险显著降低。"
        d2_en = "Historical window falls inside LLM pretraining memory, mitigated by passing zero-retune cross-market spatial blind validation."
    else:
        s2 = "WARN"
        d2_cn = "警示：大模型脑中已记忆历史宏观剧本（2020放水/2022加息/2024 AI与BTC行情），单靠同一市场历史回测极易触发隐性先验泄漏，严禁据此让 AI 自动调参！"
        d2_en = "WARNING: LLM prior memory knows historical macro regimes (2020 QE, 2022 hikes, 2024 AI/BTC); require zero-retune cross-market blind test before trusting."
    items.append({
        "id": "llm_prior_memory_leakage",
        "title_cn": "2. 大模型先验记忆泄漏审讯",
        "title_en": "2. LLM Implicit Prior-Memory Leakage Guard",
        "status": s2,
        "detail_cn": d2_cn,
        "detail_en": d2_en,
    })

    # 3) 跨市场「一字不改」空间盲测审讯
    if blind_verdict is not None:
        if blind_verdict:
            s3 = "PASS"
            t_sr = (cross_blind.get("target_metrics") or {}).get("full_sharpe")
            sr_text = f"{t_sr:.2f}" if type(t_sr) in (int, float) and math.isfinite(t_sr) else "—"
            d3_cn = f"跨市场零调参盲测通过（{cross_blind.get('source_market','').upper()} → {cross_blind.get('target_market','').upper()} 夏普 {sr_text} · 冻结指纹 #{cross_blind.get('frozen_params_sha256','')}）。"
            d3_en = f"Passed zero-retune cross-market blind test ({cross_blind.get('source_market','').upper()} -> {cross_blind.get('target_market','').upper()} Sharpe {sr_text})."
        else:
            s3 = "KILL"
            d3_cn = str(cross_blind.get("verdict_cn") or "跨市场盲测崩盘，属于单市场噪音过拟合，直接枪毙！")
            d3_en = str(cross_blind.get("verdict_en") or "Collapsed on untouched cross-market blind test — rejected as single-market overfit.")
            kill_reasons_cn.append("跨市场盲测失效")
            kill_reasons_en.append("Collapsed on cross-market blind test")
    elif isinstance(cross_blind, dict) and (
        cross_blind.get("is_hard_gate") is False or cross_blind.get("validation_scope") == "manual_diagnostic"
    ):
        s3 = "WARN"
        d3_cn = "该结果仅供参考，不参与正式空间盲测裁决。"
        d3_en = "Reference only"
    else:
        s3 = "WARN"
        d3_cn = "尚无可核实的正式空间盲测裁决，无法排除单市场局部过拟合。"
        d3_en = "Cross-market blind test unverified."
    items.append({
        "id": "cross_market_spatial_blind",
        "title_cn": "3. 跨市场「一字不改」空间盲测",
        "title_en": "3. Cross-Market Zero-Retune Spatial Blind Test",
        "status": s3,
        "detail_cn": d3_cn,
        "detail_en": d3_en,
    })

    # 4) 相关性聚类抱团与经济学正交 Carry 审讯
    eff_n = float(risk_layer.get("avg_effective_n_bets") or 0.0)
    haircut = float(risk_layer.get("avg_crowding_haircut_pct") or 0.0)
    mom_carry_corr = float(carry_attr.get("momentum_vs_carry_corr") or 0.0)
    carry_on = bool(carry_attr.get("enabled", False))
    if risk_layer:
        s4 = "PASS" if (eff_n >= 1.8 and carry_on and abs(mom_carry_corr) < 0.45) else "WARN"
        d4_cn = (
            f"有效独立押注 N_eff = {eff_n:.2f}（高相关簇去拥挤平均降权 {haircut:.1f}%）；"
            f"正交 Carry 腿（{carry_attr.get('carry_source', 'disabled')}）与动量相关性 r = {mom_carry_corr:+.3f}，"
            f"震荡市独立供血 {int(carry_attr.get('range_active_bars') or 0)} 根 K 线。"
        )
        d4_en = (
            f"Effective independent bets N_eff = {eff_n:.2f} (cluster de-crowding haircut {haircut:.1f}%); "
            f"orthogonal Carry ({carry_attr.get('carry_source', 'disabled')}) corr vs momentum r = {mom_carry_corr:+.3f}."
        )
    else:
        s4 = "WARN"
        d4_cn = "尚未获得组合相关性聚类 N_eff 与正交 Carry 归因数据。"
        d4_en = "Missing correlation-cluster N_eff and orthogonal Carry attribution metrics."
    items.append({
        "id": "portfolio_cluster_and_carry",
        "title_cn": "4. 相关性聚类分散与正交 Carry 审讯",
        "title_en": "4. Correlation Cluster Dispersion & Orthogonal Carry",
        "status": s4,
        "detail_cn": d4_cn,
        "detail_en": d4_en,
    })

    # 5) 模拟盘重放验毒与执行层省磨损审讯
    saved_bps = float(exec_opt.get("avg_saved_per_turn_bps") or 0.0)
    pin_guarded = int(exec_opt.get("pin_windows_guarded") or 0)
    if isinstance(parity, dict) and parity.get("ok") and parity.get("verdict") == "POISON_DETECTED_BLOCK":
        s5 = "KILL"
        d5_cn = str(parity.get("summary_cn") or "模拟盘与回测重放出现严重漂移，检出代码重绘或乐观滑点毒素，已冻结！")
        d5_en = str(parity.get("summary_en") or "Paper vs backtest replay diverged — poison detected & blocked!")
        kill_reasons_cn.append("模拟盘-回测重放验毒不通过")
        kill_reasons_en.append("Paper-vs-backtest parity poison detected")
    elif isinstance(parity, dict) and parity.get("ok") and parity.get("verdict") == "VERIFIED_CLEAN":
        s5 = "PASS"
        d5_cn = (
            f"模拟盘回测重放 100% 逐笔验毒通过（一致率 {parity.get('signal_agreement_pct', 100)}%）；"
            f"Maker Post-Only + TWAP 切片单次平均省磨损 {saved_bps:.1f} bps（避险/整点插针窗防护 {pin_guarded} 次）。"
        )
        d5_en = (
            f"Paper-backtest parity verified clean ({parity.get('signal_agreement_pct', 100)}% agreement); "
            f"Maker Post-Only + TWAP slicing saves ~{saved_bps:.1f} bps/turn ({pin_guarded} pin windows guarded)."
        )
    else:
        s5 = "PASS" if saved_bps >= 1.5 else "WARN"
        d5_cn = (
            f"执行层 Maker Post-Only + TWAP 平均每轮省磨损 {saved_bps:.1f} bps（规避插针窗 {pin_guarded} 次）；"
            f"模拟盘应专职用于逐笔回测验毒，切忌用 2~3 个月模拟盘改 CTA 参数（需 3~5 年全周期）。"
        )
        d5_en = (
            f"Execution Maker/TWAP saves ~{saved_bps:.1f} bps/turn ({pin_guarded} pin windows guarded); "
            f"run Paper Parity Audit strictly for code/slippage poison checks."
        )
    items.append({
        "id": "paper_parity_and_execution",
        "title_cn": "5. 模拟盘验毒与执行层确定性省磨损",
        "title_en": "5. Paper Parity Poison-Check & Execution Alpha",
        "status": s5,
        "detail_cn": d5_cn,
        "detail_en": d5_en,
    })

    n_bars = int(rich.get("bar_count") or cta.get("total_bars") or 0)
    return {
        "items": items,
        "force_reject": bool(kill_reasons_cn),
        "kill_reasons_cn": kill_reasons_cn,
        "kill_reasons_en": kill_reasons_en,
        "cumulative_trials": cumulative_trials,
        "effective_trials": effective_trials,
        "scientific_gates_blocked": sci_gates_blocked,
        "review_complete": (
            isinstance(sci_gates, dict) and sci_gates.get("all_passed") is True
            and (blind_verdict is True or optional)
            and type(oos_m.get("sharpe")) in (int, float) and math.isfinite(oos_sr)
            and (cumulative_trials < 30 or dsr_prob is not None)
        ),
        "scientific_gate_block_reasons": sci_block_reasons,
        "sample_bars": n_bars,
        "oos_sharpe": oos_sr,
    }


def _deterministic_rule_audit(snapshot: dict[str, Any]) -> dict[str, Any]:
    """无外网/无 LLM Key 时的确定性红队审讯官兜底（完全基于真实数值，绝不编造）。"""
    rich = snapshot.get("data_richness") or {}
    cta = snapshot.get("cta_summary") or {}
    cs = snapshot.get("cross_sectional_summary") or {}
    red_team = _build_red_team_interrogation(snapshot)

    level = str(rich.get("level") or "L1_NAKED_OHLCV")
    n_bars = int(rich.get("bar_count") or cta.get("total_bars") or 0)
    is_naked = bool(rich.get("is_naked_k", level == "L1_NAKED_OHLCV"))

    def _stage_sharpe(stage: str, fallback: str) -> float:
        value = (cta.get(stage) or {}).get("sharpe")
        return float(value if value is not None else cs.get(fallback) or 0.0)

    oos_sr = _stage_sharpe("stage_b_oos_20", "ls_sharpe_oos")
    is_sr = _stage_sharpe("stage_b_in_sample_80", "ls_sharpe_is")
    oos_mdd = float((cta.get("stage_b_oos_20") or {}).get("max_drawdown_pct") or 0.0)
    oos_ic = float(cs.get("oos_mean_ic") or 0.0)
    oos_icir = float(cs.get("oos_icir") or 0.0)
    retention = float((cta.get("oos_audit") or {}).get("sharpe_retention_pct") or 0.0)
    passed = (cta.get("oos_audit") or {}).get("passed_oos_gate") is True

    if red_team["force_reject"]:
        grade = "REJECT"
        reasons_cn = " / ".join(red_team["kill_reasons_cn"])
        reasons_en = " / ".join(red_team["kill_reasons_en"])
        headline = f"红队审讯一票否决（{reasons_cn}），禁止进入实盘"
        headline_en = f"Red-Team KILL ({reasons_en}); live deployment blocked"
    elif is_naked or n_bars < 800:
        grade = "REJECT"
        headline = "数据级别或样本深度不足，当前结果不可用于实盘决策"
        headline_en = "Insufficient data richness or sample depth; not eligible for live execution"
    elif passed and oos_sr >= 0.8 and red_team["review_complete"]:
        grade = "PASS"
        headline = f"样本外盲测表现稳健（OOS 夏普 {oos_sr:.2f}），可送入纸盘逐笔验毒"
        headline_en = f"Robust out-of-sample performance (OOS Sharpe {oos_sr:.2f}); cleared for paper parity verification"
    elif oos_sr > 0.1 or abs(oos_ic) >= 0.025:
        grade = "CAUTION"
        headline = f"存在温和统计边缘（OOS 夏普 {oos_sr:.2f}），须做跨市场盲测与聚类分散"
        headline_en = f"Modest edge (OOS Sharpe {oos_sr:.2f}); run cross-market blind test & cluster dispersion"
    else:
        grade = "REJECT"
        headline = f"20% 样本外盲测未过关（OOS 夏普 {oos_sr:.2f}），禁止进入实盘"
        headline_en = f"Failed 20% out-of-sample gate (OOS Sharpe {oos_sr:.2f}); live deployment blocked"

    data_audit = (
        f"当前数据评级为 {level}，有效样本 {n_bars} 根。"
        + ("检测到属于 L1 裸 K，缺失真实主动买卖额、逐笔笔数与持仓量，严禁跑微结构订单流策略，请先一键同步 Crypto 深度富数据仓。"
           if is_naked
           else "已接入真实非裸 K 订单流/衍生品字段，具备微结构研究基础。")
        + (" 样本量偏少（建议 ≥1500 根覆盖多轮体制切换）。" if n_bars < 1500 else " 样本深度已达标，覆盖多段市场周期。")
    )

    risk_l = cta.get("portfolio_risk_layer") or {}
    carry_l = cta.get("orthogonal_carry_attribution") or {}
    edge_diagnosis = (
        f"横截面 20% 盲测区 Mean CS-RankIC = {oos_ic:+.4f}，CS-ICIR = {oos_icir:+.3f}；"
        + (
            f" 组合有效独立押注 N_eff = {risk_l.get('avg_effective_n_bets', 0):.2f}，"
            f"正交 Carry 腿（{carry_l.get('carry_source', '--')}）与动量相关性 r = {carry_l.get('momentum_vs_carry_corr', 0):+.3f}。"
            if risk_l
            else ""
        )
        + (" 建议依赖跨市场物理分散与正交 Carry 而非微调动量周期。" if abs(oos_ic) < 0.025 else " 截面排序具有可观测统计显著性，可配合相关性聚类去拥挤稳步降回撤。")
    )

    costs = cta.get("cost_breakdown") or []
    worst_cost = min(costs, key=lambda x: float(x.get("drag_pct", 0.0))) if costs else None
    cost_txt = f"最大摩擦损耗来自「{worst_cost['label_cn']}」（{worst_cost['drag_pct']}%）。" if worst_cost else ""
    exec_opt = cta.get("execution_optimization") or {}
    saved_txt = (
        f" Maker/TWAP 执行优化单次平均省磨损 {float(exec_opt.get('avg_saved_per_turn_bps') or 0.0):.1f} bps（规避高危插针窗 {int(exec_opt.get('pin_windows_guarded') or 0)} 次）。"
        if exec_opt
        else ""
    )
    sci_gates_blocked = bool(red_team.get("scientific_gates_blocked", False))
    sci_reasons_txt = (
        f" 科学验证硬门禁拦截：{', '.join(red_team.get('scientific_gate_block_reasons') or [])}。"
        if sci_gates_blocked
        else ""
    )
    overfit_and_cost = (
        f"80% 样本内夏普 {is_sr:.2f} → 20% 硬锁样本外夏普 {oos_sr:.2f}（保持率 {retention:.1f}% · DSR 累计试验 {red_team['cumulative_trials']} 次），样本外最大回撤 {oos_mdd:.2f}%。"
        + sci_reasons_txt
        + cost_txt
        + saved_txt
    )

    reg_list = cta.get("regime_breakdown") or []
    best_r = max(reg_list, key=lambda x: float(x.get("cum_return_pct", 0.0))) if reg_list else None
    worst_r = min(reg_list, key=lambda x: float(x.get("cum_return_pct", 0.0))) if reg_list else None
    if best_r and worst_r:
        regime_advice = (
            f"策略在「{best_r.get('label_cn')}」表现最佳（收益 {best_r.get('cum_return_pct'):+.2f}%），"
            f"在「{worst_r.get('label_cn')}」磨损最大（收益 {worst_r.get('cum_return_pct'):+.2f}%）；"
            f"震荡市依赖正交 Carry 腿（激活 {int(carry_l.get('range_active_bars') or 0)} 根）补血并收紧相关性簇风险预算。"
        )
    else:
        regime_advice = "尚未提供 HMM 分体制拆账，请先在 HMM 体制页运行四态拆账以识别震荡磨损区间。"

    hyps = [
        "组合风控层进化：保持相关性聚类阈值 0.70 压降同涨同跌币种抱团权重，监控有效独立押注数 N_eff >= 2.0 并在极端相关性坍缩（r >= 0.78）时动态降杠。",
        "经济学正交因子配对：在 Crypto 用永续资金费率/OI 基差 Carry、在美股用波动率期限结构（VIX 升贴水/短债票息）与价格动量互补，拒绝对动量窗口做精细调参。",
        "跨市场盲测 + 执行省磨损 + 模拟盘验毒：把冻结参数一字不改送往对侧市场验证空间普适性，实盘全程走 Post-Only Maker/TWAP 避开整点插针并用模拟盘逐笔对齐回测查漏。",
    ]
    hyps_en = [
        "Portfolio Risk Layer: Enforce correlation cluster de-crowding (|r| >= 0.70), keep N_eff >= 2.0, and auto-deleverage when cross-asset correlation spikes >= 0.78.",
        "Orthogonal Economic Carry: Pair trend momentum with Funding-Rate Carry (Crypto) or VIX/yield term-structure Carry (TradFi) instead of retuning lookback periods.",
        "Cross-Market Blind Test + Execution Alpha + Parity Audit: Run zero-retune cross-market validation, enforce Maker/TWAP + pin-window guards, and audit paper-vs-backtest parity.",
    ]
    return {
        "grade": grade,
        "headline": headline,
        "headline_en": headline_en,
        "data_audit": data_audit,
        "edge_diagnosis": edge_diagnosis,
        "overfit_and_cost": overfit_and_cost,
        "regime_advice": regime_advice,
        "next_math_hypotheses": hyps,
        "next_math_hypotheses_en": hyps_en,
        "red_team_interrogation": red_team["items"],
    }


def _compact_snapshot_for_llm(snapshot: dict[str, Any]) -> dict[str, Any]:
    """将冗长 CTA/截面快照压缩为 <1.8KB 高密度统计摘要，避免本地 9B 模型 prefill 卡顿。"""
    cta = snapshot.get("cta_summary") if isinstance(snapshot.get("cta_summary"), dict) else {}
    rich = snapshot.get("data_richness") if isinstance(snapshot.get("data_richness"), dict) else {}
    cs = snapshot.get("cross_sectional_summary") if isinstance(snapshot.get("cross_sectional_summary"), dict) else {}
    fac = snapshot.get("factor_summary") if isinstance(snapshot.get("factor_summary"), dict) else {}
    cross = snapshot.get("cross_market_blind", cta.get("cross_market_blind"))
    parity = snapshot.get("parity_audit") or cta.get("parity_audit")
    sci_gates = snapshot.get("scientific_validation_gates")
    if not isinstance(sci_gates, dict):
        sci_gates = cta.get("scientific_validation_gates") if isinstance(cta.get("scientific_validation_gates"), dict) else None

    def _pick(d: Any, keys: tuple[str, ...]) -> dict[str, Any]:
        if not isinstance(d, dict):
            return {}
        return {k: d[k] for k in keys if k in d and d[k] is not None}

    blind_brief = None
    if isinstance(cross, dict):
        verdict, _ = _blind_gate_decision(cross)
        blind_brief = _pick(cross, ("ok", "status", "validation_scope", "is_hard_gate", "source_market", "target_market"))
        blind_brief["cross_market_passed"] = verdict
        if verdict is not None:
            blind_brief.update(_pick(cross, ("verdict_cn",)))

    def _stage(name: str, *extra: str) -> dict[str, Any]:
        # 兼容历史简报字段，以实际回测输出为准，零收益和零换手均有效。
        metrics = cta.get(name)
        result = _pick(metrics, ("cum_return_pct", "sharpe", "max_drawdown_pct", "turnover_x", *extra))
        if isinstance(metrics, dict):
            for key, alias in (("total_return_pct", "cum_return_pct"), ("turnover", "turnover_x")):
                if metrics.get(key) is not None:
                    result[alias] = metrics[key]
        return result

    regime_brief = [
        {
            "regime": r.get("label_cn") or r.get("regime"),
            "bars": r.get("bars"),
            "ret_pct": r.get("cum_return_pct"),
            "sharpe": r.get("sharpe"),
            "mdd_pct": r.get("max_drawdown_pct"),
        }
        for r in (cta.get("regime_breakdown") or [])[:4]
        if isinstance(r, dict)
    ]
    cost_brief = [
        {"name": c.get("label_cn") or c.get("id"), "drag_pct": c.get("drag_pct")}
        for c in (cta.get("cost_breakdown") or [])[:4]
        if isinstance(c, dict)
    ]
    sci_gates_brief = (
        {
            "all_passed": sci_gates.get("all_passed"),
            "block_reasons": [str(r) for r in (sci_gates.get("block_reasons") or [])[:8]],
            "anti_degeneracy_passed": (sci_gates.get("anti_degeneracy") or {}).get("passed"),
            "purged_wf_passed": (sci_gates.get("purged_walk_forward") or {}).get("passed"),
            "cpcv_pbo_passed": (sci_gates.get("cpcv_pbo") or {}).get("passed"),
            "pbo": (sci_gates.get("cpcv_pbo") or {}).get("pbo"),
            "multiple_testing_passed": (sci_gates.get("multiple_testing") or {}).get("passed"),
            "dsr_prob": (sci_gates.get("multiple_testing") or {}).get("dsr_prob"),
        }
        if isinstance(sci_gates, dict)
        else None
    )
    return {
        "market": snapshot.get("market"),
        "interval": snapshot.get("interval"),
        "cumulative_trials": snapshot.get("cumulative_trials") or cta.get("n_trials_dsr") or 12,
        "effective_trials": snapshot.get("effective_trials"),
        "scientific_validation_gates": sci_gates_brief,
        "data_richness": _pick(rich, ("level", "bar_count", "is_naked_k", "symbols_count")),
        "cross_sectional": _pick(cs, ("oos_mean_ic", "oos_icir", "ls_sharpe_is", "ls_sharpe_oos")),
        "factor": _pick(fac, ("oos_ic", "oos_icir", "neff_tstat", "score")),
        "cta": {
            "total_bars": cta.get("total_bars"),
            "in_sample_80": _stage("stage_b_in_sample_80", "win_rate_pct"),
            "oos_20": _stage("stage_b_oos_20", "win_rate_pct", "dsr_prob"),
            "full": _stage("stage_b_hifi_full", "dsr_prob"),
            "oos_audit": _pick(cta.get("oos_audit"), ("passed_oos_gate", "sharpe_retention_pct")),
            "risk_layer": _pick(cta.get("portfolio_risk_layer"), ("avg_effective_n_bets", "avg_crowding_haircut_pct", "extreme_vol_cut_bars")),
            "carry": _pick(cta.get("orthogonal_carry_attribution"), ("enabled", "carry_source", "momentum_vs_carry_corr", "range_active_bars")),
            "execution": _pick(cta.get("execution_optimization"), ("avg_saved_per_turn_bps", "total_saved_pct", "pin_windows_guarded")),
            "costs": cost_brief,
            "regimes": regime_brief,
        },
        "cross_market_blind": blind_brief,
        "parity_audit": _pick(parity, ("ok", "verdict", "signal_agreement_pct")) if isinstance(parity, dict) else None,
    }


def diagnose_research_snapshot(
    snapshot: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    use_llm: bool = True,
    http_post: Any = None,
    llm_timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """调用已配置 LLM（或确定性红队审讯官兜底）生成只读中文科研诊断报告。"""
    t0 = time.perf_counter()
    cta_raw = snapshot.get("cta_summary") if isinstance(snapshot.get("cta_summary"), dict) else {}
    cta_compact = {k: v for k, v in cta_raw.items() if k != "curves"} if cta_raw else {}
    full_payload = {
        "market": snapshot.get("market"),
        "interval": snapshot.get("interval"),
        "cumulative_trials": snapshot.get("cumulative_trials"),
        "effective_trials": snapshot.get("effective_trials"),
        "scientific_validation_gates": snapshot.get("scientific_validation_gates"),
        "cross_market_blind": snapshot.get("cross_market_blind", cta_raw.get("cross_market_blind")),
        "parity_audit": snapshot.get("parity_audit"),
        "data_richness": snapshot.get("data_richness"),
        "cross_sectional_summary": snapshot.get("cross_sectional_summary"),
        "cta_summary": cta_compact,
        "factor_summary": snapshot.get("factor_summary"),
    }
    red_team = _build_red_team_interrogation(full_payload)
    llm_brief = _compact_snapshot_for_llm(full_payload)
    rule_report = _deterministic_rule_audit(full_payload)
    rule_grade = str(rule_report.get("grade") or "CAUTION").upper()
    grade_order = {"REJECT": 0, "CAUTION": 1, "PASS": 2}
    if rule_grade not in grade_order:
        rule_grade = "CAUTION"

    if use_llm:
        try:
            cfg = load_runtime_config(runtime_config_path) if runtime_config_path else load_runtime_config()
            eff_timeout = (
                float(llm_timeout_seconds)
                if llm_timeout_seconds is not None and float(llm_timeout_seconds) > 0
                else min(float(getattr(cfg, "llm_timeout_seconds", 25.0) or 25.0), 25.0)
            )
            user_prompt = "请以冷酷量化红队审讯官身份审阅以下精简科研统计摘要（JSON）：\n" + json.dumps(llm_brief, ensure_ascii=False)
            prompt_sha256 = hashlib.sha256((_SYSTEM_PROMPT + "\n" + user_prompt).encode("utf-8")).hexdigest()[:16]
            res = call_chat_completion(
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                cfg=cfg,
                secrets_path=secrets_path,
                max_tokens=680,
                temperature=0.2,
                timeout_seconds=eff_timeout,
                http_post=http_post,
            )
            raw_content = res.get("content") or res.get("raw") or json.dumps(res.get("parsed") or {}, ensure_ascii=False, sort_keys=True)
            response_sha256 = hashlib.sha256(str(raw_content).encode("utf-8")).hexdigest()[:16]
            parsed = res.get("parsed")
            if isinstance(parsed, dict) and parsed.get("headline"):
                hyps = parsed.get("next_math_hypotheses")
                if not isinstance(hyps, list):
                    hyps = []
                raw_llm_grade = str(parsed.get("grade") or "CAUTION").upper()
                if raw_llm_grade not in grade_order:
                    raw_llm_grade = "CAUTION"
                final_grade = min((rule_grade, raw_llm_grade), key=lambda g: grade_order[g])
                if red_team["force_reject"]:
                    final_grade = "REJECT"
                gov = {
                    "rule_grade": rule_grade,
                    "llm_raw_grade": raw_llm_grade,
                    "final_grade": final_grade,
                    "downgraded_by_rule": grade_order[final_grade] < grade_order[raw_llm_grade],
                    "scientific_gates_blocked": bool(red_team.get("scientific_gates_blocked", False)),
                    "scientific_gate_block_reasons": list(red_team.get("scientific_gate_block_reasons") or []),
                    "model_id": str(res.get("model") or ""),
                    "prompt_sha256": prompt_sha256,
                    "response_sha256": response_sha256,
                }
                next_directive = sanitize_llm_experiment_directive(parsed.get("next_experiment_directive"))
                return {
                    "ok": True,
                    "mode": "llm",
                    "provider": str(res.get("provider") or ""),
                    "model": str(res.get("model") or ""),
                    "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
                    "readonly_guard": "LLM 仅做只读红队审讯与受控科研假设副驾驶，绝不替代数学下买卖单",
                    "audit_governance": gov,
                    "report": {
                        "grade": final_grade,
                        "headline": rule_report["headline"] if gov["downgraded_by_rule"] else str(parsed["headline"]),
                        "data_audit": str(parsed.get("data_audit") or ""),
                        "edge_diagnosis": str(parsed.get("edge_diagnosis") or ""),
                        "overfit_and_cost": str(parsed.get("overfit_and_cost") or ""),
                        "regime_advice": str(parsed.get("regime_advice") or ""),
                        "next_math_hypotheses": [str(x) for x in hyps[:4] if str(x).strip()],
                        "next_experiment_directive": next_directive,
                        "red_team_interrogation": red_team["items"],
                        "audit_governance": gov,
                    },
                }
        except Exception as err:  # noqa: BLE001
            gov_fb = {
                "rule_grade": rule_grade,
                "llm_raw_grade": None,
                "final_grade": rule_grade,
                "downgraded_by_rule": False,
                "scientific_gates_blocked": bool(red_team.get("scientific_gates_blocked", False)),
                "scientific_gate_block_reasons": list(red_team.get("scientific_gate_block_reasons") or []),
                "model_id": "red_team_engine_v3",
                "prompt_sha256": None,
                "response_sha256": None,
            }
            fallback = dict(rule_report, audit_governance=gov_fb)
            return {
                "ok": True,
                "mode": "rule_fallback",
                "provider": "deterministic_red_team_auditor",
                "model": "red_team_engine_v3",
                "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
                "llm_fallback_reason": f"{type(err).__name__}: {err}",
                "readonly_guard": "LLM 仅做只读红队审讯与脏活副驾驶，绝不微调参数、绝不替代数学下买卖单",
                "audit_governance": gov_fb,
                "report": fallback,
            }

    gov_rule = {
        "rule_grade": rule_grade,
        "llm_raw_grade": None,
        "final_grade": rule_grade,
        "downgraded_by_rule": False,
        "scientific_gates_blocked": bool(red_team.get("scientific_gates_blocked", False)),
        "scientific_gate_block_reasons": list(red_team.get("scientific_gate_block_reasons") or []),
        "model_id": "red_team_engine_v3",
        "prompt_sha256": None,
        "response_sha256": None,
    }
    return {
        "ok": True,
        "mode": "rule_fallback",
        "provider": "deterministic_red_team_auditor",
        "model": "red_team_engine_v3",
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
        "readonly_guard": "LLM 仅做只读红队审讯与脏活副驾驶，绝不微调参数、绝不替代数学下买卖单",
        "audit_governance": gov_rule,
        "report": dict(rule_report, audit_governance=gov_rule),
    }
