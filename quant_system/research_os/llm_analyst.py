"""PrismQuant Research OS 2.0 — LLM 只读量化科研审稿官（绝不替代数学下买卖单）。

核心职责：
- 仅消费结构化的真实统计产物（数据富度级别 L1/L2/L3、样本量、截面/动量 IC & ICIR、
  纯数学 CTA 80% 样本内 vs 20% 盲测 OOS 对照、HMM 分体制盈亏、实盘损耗拆解）；
- 通过项目统一 LLM 网关（DeepSeek / OpenAI / Gemini / Ollama）生成通俗易懂的中文科研诊断书；
- 严禁生成任何买卖指令、具体点位或做多/做空建议；若未配置 LLM 或超时，自动无缝切至确定性统计规则审稿兜底。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from quant_system.llm.provider_gateway import call_chat_completion
from quant_system.runtime_config import load_runtime_config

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

_FACTOR_MINING_SYSTEM_PROMPT = """你是一位机构级量化 Alpha 因子研发科学家（只输出严格合法 JSON，绝不输出 Markdown 解释）。
你的任务是：基于当前市场、周期、HMM 体制和历史已淘汰因子的缺陷，提出 2~3 条具有清晰经济学逻辑（非过拟合）、与现有精英因子低相关的新候选 AST 公式，供下游纯数学 PSI 漂移 + 相关性去重 + 80% 样本内验毒引擎冷酷检验。

严格允许使用的 AST 白名单算子：
- 时序算子：ts_zscore(x, w), ts_ema(x, w), ts_mean(x, w), ts_std(x, w), ts_ret(x, w), ts_delta(x, w), ts_rank(x, w), ts_recency(x, w)
- 数学算子：s_log1p(x), clip(x, lo, hi), winsorize(x, k), abs(x) 以及 + - * /
严格允许使用的特征字段（禁止编造字段名）：
- close, volume, rv_14, ret_1, vwap_dist, kaufman_er, rsi, orderflow_imbalance, buy_ratio, trade_count, amihud_illiq, np_entropy, funding_pressure, oi_change_z
（注：美股 tradfi 市场严禁使用 funding_pressure 与 oi_change_z）

必须严格返回合法 JSON 对象：
{
  "candidates": [
    {
      "id": "llm_alpha_short_slug",
      "name_cn": "简短中文因子名（≤14字）",
      "name_en": "Short English Factor Name",
      "formula": "合法单行 AST 表达式",
      "rationale_cn": "一句话经济学逻辑（≤32字）",
      "rationale_en": "One-sentence economic rationale"
    }
  ]
}
"""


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
) -> dict[str, Any]:
    """真正调用已配置 LLM 提出 2~3 条新 AST 因子蓝图，并立即执行 AST 安全白名单与数值健壮性预检。"""
    if not use_llm:
        return {"ok": False, "mode": "disabled", "blueprints": [], "rejected": 0}

    import numpy as np

    from quant_system.research_os.factor_lab import compile_and_eval_factor

    t0 = time.perf_counter()
    try:
        cfg = load_runtime_config(runtime_config_path) if runtime_config_path else load_runtime_config()
        eff_timeout = (
            float(llm_timeout_seconds)
            if llm_timeout_seconds is not None and float(llm_timeout_seconds) > 0
            else min(float(getattr(cfg, "llm_timeout_seconds", 18.0) or 18.0), 18.0)
        )
        is_tradfi = str(market or "").lower().startswith("tradfi")
        ctx_payload = {
            "market": market,
            "interval": interval,
            "current_hmm_regime": current_regime,
            "forbid_crypto_deriv_fields": is_tradfi,
            "existing_formulas": [str(f) for f in (existing_formulas or [])[:12]],
            "recent_pruned_or_weak": (pruned_summary or [])[:6],
            "target_count": max(1, min(4, int(max_candidates))),
        }
        user_prompt = "请基于以下研究上下文生成新的经济学假设 AST 因子公式（JSON）：\n" + json.dumps(ctx_payload, ensure_ascii=False)
        res = call_chat_completion(
            messages=[
                {"role": "system", "content": _FACTOR_MINING_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            cfg=cfg,
            secrets_path=secrets_path,
            max_tokens=560,
            temperature=0.45,
            timeout_seconds=eff_timeout,
            http_post=http_post,
        )
        parsed = res.get("parsed")
        raw_cands = parsed.get("candidates") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        if not isinstance(raw_cands, list):
            raw_cands = []

        # 构造轻量 48-bar 确定性探针验证 AST 语法合法、无非法算子、输出有限数值
        rng = np.random.default_rng(2026)
        n_probe = 48
        px = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, size=n_probe)))
        probe_fields: dict[str, np.ndarray] = {
            "close": px,
            "volume": rng.uniform(500.0, 5000.0, size=n_probe),
            "rv_14": rng.uniform(0.005, 0.025, size=n_probe),
            "ret_1": np.diff(px, prepend=px[0]) / np.maximum(px, 1e-6),
            "vwap_dist": rng.normal(0.0, 0.01, size=n_probe),
            "kaufman_er": rng.uniform(0.1, 0.9, size=n_probe),
            "rsi": rng.uniform(25.0, 75.0, size=n_probe),
            "orderflow_imbalance": rng.normal(0.0, 0.3, size=n_probe),
            "buy_ratio": rng.uniform(0.35, 0.65, size=n_probe),
            "trade_count": rng.uniform(50.0, 800.0, size=n_probe),
            "amihud_illiq": rng.uniform(0.01, 0.5, size=n_probe),
            "np_entropy": rng.uniform(0.2, 1.5, size=n_probe),
            "funding_pressure": np.zeros(n_probe) if is_tradfi else rng.normal(0.0, 1.0, size=n_probe),
            "oi_change_z": np.zeros(n_probe) if is_tradfi else rng.normal(0.0, 1.0, size=n_probe),
        }

        existing_set = {str(x).strip() for x in (existing_formulas or [])}
        accepted: list[dict[str, Any]] = []
        rejected = 0
        for idx, item in enumerate(raw_cands):
            if len(accepted) >= max(1, min(4, int(max_candidates))):
                break
            if not isinstance(item, dict):
                rejected += 1
                continue
            formula = str(item.get("formula") or "").strip()
            if not formula or len(formula) > 180 or formula in existing_set:
                rejected += 1
                continue
            if is_tradfi and ("funding_pressure" in formula or "oi_change_z" in formula):
                rejected += 1
                continue
            try:
                vals = compile_and_eval_factor(formula, probe_fields)
                if vals.size != n_probe or not bool(np.any(np.isfinite(vals))) or float(np.nanstd(vals)) <= 1e-12:
                    rejected += 1
                    continue
            except Exception:  # noqa: BLE001
                rejected += 1
                continue

            existing_set.add(formula)
            slug = hashlib.sha256(formula.encode("utf-8")).hexdigest()[:6]
            accepted.append({
                "id": f"llm_gen_{slug}",
                "name_cn": str(item.get("name_cn") or f"LLM假设因子#{idx + 1}").strip()[:24],
                "name_en": str(item.get("name_en") or f"LLM Alpha #{idx + 1}").strip()[:36],
                "formula": formula,
                "rationale_cn": str(item.get("rationale_cn") or "LLM 基于体制与历史失败教训现造的 AST 候选假设").strip()[:100],
                "rationale_en": str(item.get("rationale_en") or "LLM-synthesized AST alpha hypothesis").strip()[:120],
                "origin": "llm_generated",
            })

        return {
            "ok": bool(accepted),
            "mode": "llm",
            "provider": str(res.get("provider") or ""),
            "model": str(res.get("model") or ""),
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "blueprints": accepted,
            "rejected": rejected,
        }
    except Exception as err:  # noqa: BLE001
        return {
            "ok": False,
            "mode": "fallback_static",
            "reason": f"{type(err).__name__}: {err}",
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "blueprints": [],
            "rejected": 0,
        }


def _build_red_team_interrogation(snapshot: dict[str, Any]) -> dict[str, Any]:
    """构建冷酷的 5 维红队审讯清单与硬核一票否决标记（纯确定性真实数值驱动）。"""
    cta = snapshot.get("cta_summary") or {}
    rich = snapshot.get("data_richness") or {}
    cumulative_trials = int(snapshot.get("cumulative_trials") or cta.get("n_trials_dsr") or 12)
    full_m = cta.get("stage_b_hifi_full") or {}
    oos_m = cta.get("stage_b_oos_20") or {}
    dsr_prob = float(full_m.get("dsr_prob") or 0.0)
    oos_sr = float(oos_m.get("sharpe") or 0.0)

    cross_blind = snapshot.get("cross_market_blind") or cta.get("cross_market_blind")
    parity = snapshot.get("parity_audit") or cta.get("parity_audit")
    risk_layer = cta.get("portfolio_risk_layer") or {}
    carry_attr = cta.get("orthogonal_carry_attribution") or {}
    exec_opt = cta.get("execution_optimization") or {}

    items: list[dict[str, Any]] = []
    kill_reasons_cn: list[str] = []
    kill_reasons_en: list[str] = []

    # 1) 多重检验与统计窥探审讯
    if cumulative_trials >= 30 and dsr_prob < 0.50:
        s1 = "WARN" if dsr_prob >= 0.30 else "KILL"
        d1_cn = f"累计回测试验已达 {cumulative_trials} 次，DSR 置信仅 {dsr_prob*100:.0f}%（< 50%），警惕“抛 1000 次硬币挑正面最多那次”的统计偷看。"
        d1_en = f"{cumulative_trials} cumulative trials analyzed; DSR confidence only {dsr_prob*100:.0f}% (<50%) — high multiple-testing snooping risk."
        if s1 == "KILL":
            kill_reasons_cn.append("多重检验 DSR 过低")
            kill_reasons_en.append("Failed multiple-testing DSR gate")
    else:
        s1 = "PASS" if dsr_prob >= 0.55 else "WARN"
        d1_cn = f"累计计入 DSR 惩罚试验 {cumulative_trials} 次，当前 DSR 置信 {dsr_prob*100:.0f}%。"
        d1_en = f"Cumulative DSR trial count: {cumulative_trials}; deflated Sharpe confidence {dsr_prob*100:.0f}%."
    items.append({
        "id": "multiple_testing_snooping",
        "title_cn": "1. 多重检验与统计偷看审讯",
        "title_en": "1. Multiple-Testing Data Snooping Audit",
        "status": s1,
        "detail_cn": d1_cn,
        "detail_en": d1_en,
    })

    # 2) LLM 先验记忆泄漏警戒审讯
    has_blind_pass = bool(isinstance(cross_blind, dict) and cross_blind.get("cross_market_passed") is True)
    if has_blind_pass:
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
    if isinstance(cross_blind, dict) and cross_blind.get("ok"):
        if bool(cross_blind.get("cross_market_passed")):
            s3 = "PASS"
            t_sr = float((cross_blind.get("target_metrics") or {}).get("full_sharpe") or 0.0)
            d3_cn = f"跨市场零调参盲测通过（{cross_blind.get('source_market','').upper()} → {cross_blind.get('target_market','').upper()} 夏普 {t_sr:.2f} · 冻结指纹 #{cross_blind.get('frozen_params_sha256','')}）。"
            d3_en = f"Passed zero-retune cross-market blind test ({cross_blind.get('source_market','').upper()} -> {cross_blind.get('target_market','').upper()} Sharpe {t_sr:.2f})."
        else:
            s3 = "KILL"
            d3_cn = str(cross_blind.get("verdict_cn") or "跨市场盲测崩盘，属于单市场噪音过拟合，直接枪毙！")
            d3_en = str(cross_blind.get("verdict_en") or "Collapsed on untouched cross-market blind test — rejected as single-market overfit.")
            kill_reasons_cn.append("跨市场盲测失效")
            kill_reasons_en.append("Collapsed on cross-market blind test")
    else:
        s3 = "WARN"
        d3_cn = "尚未执行跨市场「一字不改」空间盲测（如美股定参直投加密池），无法排除单市场局部过拟合。"
        d3_en = "Zero-retune cross-market spatial blind test not yet executed; single-market overfit unverified."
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

    oos_sr = float((cta.get("stage_b_oos_20") or {}).get("sharpe") or cs.get("ls_sharpe_oos") or 0.0)
    is_sr = float((cta.get("stage_b_in_sample_80") or {}).get("sharpe") or cs.get("ls_sharpe_is") or 0.0)
    oos_mdd = float((cta.get("stage_b_oos_20") or {}).get("max_drawdown_pct") or 0.0)
    oos_ic = float(cs.get("oos_mean_ic") or 0.0)
    oos_icir = float(cs.get("oos_icir") or 0.0)
    retention = float((cta.get("oos_audit") or {}).get("sharpe_retention_pct") or 0.0)
    passed = bool((cta.get("oos_audit") or {}).get("passed_oos_gate", False))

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
    elif passed and oos_sr >= 0.8:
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
    overfit_and_cost = (
        f"80% 样本内夏普 {is_sr:.2f} → 20% 硬锁样本外夏普 {oos_sr:.2f}（保持率 {retention:.1f}% · DSR 累计试验 {red_team['cumulative_trials']} 次），样本外最大回撤 {oos_mdd:.2f}%。"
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
    cross = snapshot.get("cross_market_blind") or cta.get("cross_market_blind")
    parity = snapshot.get("parity_audit") or cta.get("parity_audit")

    def _pick(d: Any, keys: tuple[str, ...]) -> dict[str, Any]:
        if not isinstance(d, dict):
            return {}
        return {k: d[k] for k in keys if k in d and d[k] is not None}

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
    return {
        "market": snapshot.get("market"),
        "interval": snapshot.get("interval"),
        "cumulative_trials": snapshot.get("cumulative_trials") or cta.get("n_trials_dsr") or 12,
        "data_richness": _pick(rich, ("level", "bar_count", "is_naked_k", "symbols_count")),
        "cross_sectional": _pick(cs, ("oos_mean_ic", "oos_icir", "ls_sharpe_is", "ls_sharpe_oos")),
        "factor": _pick(fac, ("oos_ic", "oos_icir", "neff_tstat", "score")),
        "cta": {
            "total_bars": cta.get("total_bars"),
            "in_sample_80": _pick(cta.get("stage_b_in_sample_80"), ("cum_return_pct", "sharpe", "max_drawdown_pct", "win_rate_pct", "turnover_x")),
            "oos_20": _pick(cta.get("stage_b_oos_20"), ("cum_return_pct", "sharpe", "max_drawdown_pct", "win_rate_pct", "dsr_prob")),
            "full": _pick(cta.get("stage_b_hifi_full"), ("cum_return_pct", "sharpe", "max_drawdown_pct", "dsr_prob")),
            "oos_audit": _pick(cta.get("oos_audit"), ("passed_oos_gate", "sharpe_retention_pct")),
            "risk_layer": _pick(cta.get("portfolio_risk_layer"), ("avg_effective_n_bets", "avg_crowding_haircut_pct", "extreme_vol_cut_bars")),
            "carry": _pick(cta.get("orthogonal_carry_attribution"), ("enabled", "carry_source", "momentum_vs_carry_corr", "range_active_bars")),
            "execution": _pick(cta.get("execution_optimization"), ("avg_saved_per_turn_bps", "total_saved_pct", "pin_windows_guarded")),
            "costs": cost_brief,
            "regimes": regime_brief,
        },
        "cross_market_blind": _pick(cross, ("ok", "cross_market_passed", "source_market", "target_market", "verdict_cn")) if isinstance(cross, dict) else None,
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
        "cross_market_blind": snapshot.get("cross_market_blind"),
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
                        "headline": str(parsed.get("headline") or ""),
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
